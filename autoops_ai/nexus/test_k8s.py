"""Kubernetes stage against fake_kubectl.py: safety lock, faults, agents, sandbox namespaces.

These tests never reach a real cluster. The real check is a run on the kind cluster.
"""
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from . import k8s_fixture
from .k8s_fixture import (K8sSafetyError, K8sWorkload, cleanup_stale_namespaces, register_kubernetes,
                          unregister_kubernetes)
from .runtime import Runtime
from .workload import FAULTS

FAKE = Path(__file__).with_name("fake_kubectl.py")


class KubernetesLab(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        kubeconfig = root / "autoops-kind.yaml"
        kubeconfig.write_text("# placeholder: the fake kubectl does not read it\n")
        wrapper = root / "kubectl"
        wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE}" "$@"\n')
        wrapper.chmod(wrapper.stat().st_mode | stat.S_IXUSR)
        self.state, self.log = root / "cluster.json", root / "calls.jsonl"
        environment = mock.patch.dict(os.environ, {
            "NEXUS_KUBECONFIG": str(kubeconfig), "NEXUS_KUBECTL": str(wrapper),
            "FAKE_KUBE_STATE": str(self.state), "FAKE_KUBE_LOG": str(self.log)})
        environment.start()
        self.addCleanup(environment.stop)
        poll = mock.patch.object(k8s_fixture, "POLL_SECONDS", 0.01)
        poll.start()
        self.addCleanup(poll.stop)
        register_kubernetes()
        self.addCleanup(unregister_kubernetes)

    def runtime(self):
        runtime = Runtime(Path(self.temp.name) / f"events-{len(os.listdir(self.temp.name))}.sqlite3", telemetry_interval=60)
        self.addCleanup(runtime.close)
        return runtime

    def namespaces(self):
        return set(json.loads(self.state.read_text())["namespaces"])

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def incident(self, runtime):
        return json.loads(runtime.view)["incident"]

    def test_safety_lock(self):
        for env, message in (({"FAKE_KUBE_CONTEXT": "gke_company_cluster"}, "locked to the kind-autoops context"),
                             ({"FAKE_KUBE_SERVER": "https://34.120.0.10"}, "must run on this machine"),
                             ({"NEXUS_KUBECONFIG": str(Path(self.temp.name) / "config")}, "locked to ~/.kube/autoops-kind.yaml")):
            with self.subTest(env=env), mock.patch.dict(os.environ, env):
                with self.assertRaisesRegex(K8sSafetyError, message):
                    K8sWorkload()
        self.assertFalse(self.state.exists() and self.namespaces())   # nothing was created

    def test_each_fault_is_detected_planned_sandboxed_and_repaired(self):
        runtime = self.runtime()
        live = self.namespaces()
        self.assertEqual(len(live), 1)
        expected = {"bad_image": "rollback_release", "crashloop": "rollback_release",
                    "oom": "restore_memory_limit", "scaled_zero": "restore_replicas"}
        for fault, action in expected.items():
            with self.subTest(fault=fault):
                summary = runtime.command("autopilot", {"scenario": fault})
                self.assertEqual(summary["status"], "awaiting approval")
                self.assertEqual(summary["priority"], "P1")                     # orders on Kubernetes is critical
                incident = self.incident(runtime)
                self.assertEqual(incident["diagnosis"]["forecast"], [action])
                reference = next(row for row in incident["branches"] if row["id"] == "reference")
                self.assertEqual(reference["status"], "verified")
                self.assertTrue(reference["equivalent"])
                observe = next(row for row in incident["branches"] if row["id"] == "observe")
                self.assertFalse(observe["outcome"]["passed"])                  # doing nothing stays broken
                self.assertEqual(self.namespaces(), live)                       # sandbox namespaces deleted
                approval = runtime.command("review", {"branch": "reference", "decision": "approve",
                                                      "hash": reference["compilation"]["compiled_hash"],
                                                      "fingerprint": reference["fingerprint"]})
                receipt = runtime.command("execute", {"approval": approval["id"]})
                self.assertTrue(receipt["outcome"]["passed"], receipt["outcome"]["error"])
                self.assertTrue(receipt["outcome"]["final"]["kubernetes"]["ok"])
                self.assertEqual(receipt["outcome"]["mutations"][0]["action"], action)
                runtime.command("reset", {})
                live = self.namespaces()
                self.assertEqual(len(live), 1)

    def test_every_kubectl_call_is_pinned(self):
        runtime = self.runtime()
        runtime.command("autopilot", {"scenario": "oom"})
        calls = self.calls()
        self.assertGreater(len(calls), 10)
        for call in calls:
            self.assertEqual(call[0], "--kubeconfig")
            self.assertTrue(call[1].endswith("/autoops-kind.yaml"))
            self.assertEqual(call[2:4], ["--context", "kind-autoops"])
        self.assertTrue(all(call[4] != "delete" or call[5] == "namespace" and call[6].startswith("nexus-") for call in calls))

    def test_metrics_and_sla_see_the_kubernetes_service(self):
        from .metrics import render
        runtime = self.runtime()
        runtime.command("autopilot", {"scenario": "bad_image"})
        text = runtime.read(render, runtime)
        self.assertIn('nexus_service_up{name="Orders on Kubernetes",service="k8s_orders"} 0', text)
        self.assertIn("nexus_sla_level 1", text)

    def test_stale_namespaces_are_removed_at_startup(self):
        leftover = K8sWorkload()                       # a copy whose owner "crashed" without closing it
        self.assertEqual(self.namespaces(), {leftover.namespace})
        self.assertEqual(cleanup_stale_namespaces(), [leftover.namespace])
        self.assertEqual(self.namespaces(), set())

    def test_server_cleans_up_on_sigterm(self):
        environment = os.environ | {"NEXUS_KUBERNETES": "1", "NEXUS_K8S_POLL_SECONDS": "0.01", "PYTHONDONTWRITEBYTECODE": "1"}
        server = subprocess.Popen([sys.executable, "-B", "-m", "autoops_ai.nexus.server", "--port", "0",
                                   "--journal", str(Path(self.temp.name) / "server.sqlite3")],
                                  cwd=Path(__file__).resolve().parents[2], env=environment,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            for line in server.stdout:
                if line.startswith("Nexus local API"):
                    break
            self.assertEqual(len(self.namespaces()), 1)
            server.send_signal(signal.SIGTERM)
            self.assertEqual(server.wait(timeout=30), 0)
        finally:
            if server.poll() is None:
                server.kill()
            server.stdout.close()
        self.assertEqual(self.namespaces(), set())

    def test_registration_is_reversible(self):
        self.assertIn("bad_image", FAULTS)
        unregister_kubernetes()
        self.assertNotIn("bad_image", FAULTS)
        register_kubernetes()


if __name__ == "__main__":
    unittest.main()

"""Checks for GET /metrics and the Grafana dashboard that reads it."""
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import re
import tempfile
import threading
import unittest

from .metrics import render
from .runtime import Runtime
from .server import handler

DASHBOARD = Path(__file__).resolve().parents[1] / "observability" / "grafana" / "dashboards" / "nexus.json"
SAMPLE = re.compile(r'^([a-zA-Z_:][a-zA-Z0-9_:]*)(\{([a-zA-Z_][a-zA-Z0-9_]*="(?:[^"\\]|\\.)*",?)*\})? (-?[0-9.]+(?:e[+-]?[0-9]+)?|NaN|[+-]Inf)$')


def parse(text):
    """Strict check of the Prometheus text format. Returns {name: [(labels text, value)]}."""
    declared, samples = {}, {}
    for line in text.splitlines():
        if line.startswith("# HELP "):
            continue
        if line.startswith("# TYPE "):
            _, _, name, kind = line.split(" ")
            assert kind in ("gauge", "counter"), line
            declared[name] = kind
            continue
        match = SAMPLE.match(line)
        assert match, f"invalid sample line: {line!r}"
        assert match.group(1) in declared, f"sample before TYPE: {line!r}"
        samples.setdefault(match.group(1), []).append((match.group(2) or "", float(match.group(4))))
    return declared, samples


class Metrics(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.runtime = Runtime(Path(self.temp.name) / "events.sqlite3", telemetry_interval=60)
        self.addCleanup(self.runtime.close)

    def metrics(self):
        return parse(self.runtime.read(render, self.runtime))

    def value(self, samples, name, label=""):
        return next(value for labels, value in samples[name] if label in labels)

    def test_healthy_lab(self):
        declared, samples = self.metrics()
        self.assertEqual(self.value(samples, "nexus_up"), 1)
        self.assertEqual(self.value(samples, "nexus_incident_active"), 0)
        self.assertEqual(self.value(samples, "nexus_sla_level"), -1)
        self.assertEqual(self.value(samples, "nexus_service_up", 'service="sqlite"'), 1)
        self.assertIn("nexus_opsforge_rejections", declared)       # declared even before any data

    def test_open_incident_then_recovery(self):
        self.runtime.command("autopilot", {"scenario": "lock_guard"})
        _, samples = self.metrics()
        self.assertEqual(self.value(samples, "nexus_incident_active"), 1)
        self.assertEqual(self.value(samples, "nexus_sla_level"), 0)
        self.assertEqual(self.value(samples, "nexus_service_up", 'service="sqlite"'), 0)
        incident = json.loads(self.runtime.view)["incident"]
        branch = next(row for row in incident["branches"] if row["id"] == incident["recommendation"])
        approval = self.runtime.command("review", {"branch": branch["id"], "decision": "approve",
                                                   "hash": branch["compilation"]["compiled_hash"],
                                                   "fingerprint": branch["fingerprint"]})
        self.runtime.command("execute", {"approval": approval["id"]})
        _, samples = self.metrics()
        self.assertEqual(self.value(samples, "nexus_incident_active"), 0)
        self.assertEqual(self.value(samples, "nexus_incidents_verified"), 1)
        self.assertEqual(self.value(samples, "nexus_service_up", 'service="sqlite"'), 1)
        self.assertGreater(self.value(samples, "nexus_recovery_seconds_last"), 0)
        self.assertEqual(self.value(samples, "nexus_planner_verified", 'planner="reference"'), 1)
        self.assertEqual(self.value(samples, "nexus_trust_score", "release_maintenance_lock"), 1)

    def test_dashboard_only_uses_exported_metrics(self):
        declared, _ = self.metrics()
        dashboard = json.loads(DASHBOARD.read_text())
        self.assertEqual(dashboard["uid"], "autoops-nexus")
        used = {name for panel in dashboard["panels"] for target in panel["targets"]
                for name in re.findall(r"\bnexus_[a-z_]+\b", target["expr"])}
        self.assertTrue(used)
        self.assertEqual(used - set(declared), set())
        for panel in dashboard["panels"]:
            self.assertEqual(panel["datasource"]["uid"], "nexus-prometheus")
        self.assertEqual(len({panel["id"] for panel in dashboard["panels"]}), len(dashboard["panels"]))

    def test_metrics_endpoint(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler(self.runtime, set()))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        client = HTTPConnection("127.0.0.1", server.server_port, timeout=4)
        client.request("GET", "/metrics")
        reply = client.getresponse()
        body = reply.read().decode()
        client.close()
        self.assertEqual(reply.status, 200)
        self.assertTrue(reply.headers["Content-Type"].startswith("text/plain; version=0.0.4"))
        parse(body)


if __name__ == "__main__":
    unittest.main()

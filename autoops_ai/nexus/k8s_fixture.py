"""A Kubernetes workload for the Nexus lab, on the local kind cluster only.

Off by default. register_kubernetes() (called by the server when NEXUS_KUBERNETES=1) adds
four faults, three catalogue capabilities and one service. Each Twin then owns its own
namespace with an `orders` deployment and service, so live and sandbox copies are isolated,
and the namespace is deleted when the twin closes.

Safety lock: every kubectl call is pinned to the kubeconfig file autoops-kind.yaml and the
context kind-autoops, and the workload refuses to start unless that context points at a
cluster on this machine (127.0.0.1 / localhost). It cannot reach any other cluster.

All capability values are integers so OpsForge's typed transitions apply unchanged:
release id (0 = approved), memory limit in MiB, replica count.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
from urllib.parse import urlsplit
from uuid import uuid4

CONTEXT = "kind-autoops"
KUBECONFIG_NAME = "autoops-kind.yaml"
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
APP = "orders"
SERVICE_ID = "k8s_orders"

IMAGE = "nginx:1.27"
# The app briefly needs ~48 MiB before serving, so a too-small memory limit gets it OOMKilled.
APP_COMMAND = ["sh", "-c", "head -c 48m /dev/zero | tail > /dev/null; exec nginx -g 'daemon off;'"]
CRASH_COMMAND = ["sh", "-c", "echo 'orders: required configuration missing, exiting'; exit 1"]
RELEASES = {0: (IMAGE, APP_COMMAND), 1: ("nginx:does-not-exist", APP_COMMAND), 2: (IMAGE, CRASH_COMMAND)}
BASELINE = {"rollback_release": 0, "restore_memory_limit": 128, "restore_replicas": 2}

K8S_FAULTS = {
    "bad_image": ("Bad image tag (ImagePullBackOff)", "kubernetes", ("rollback_release",)),
    "crashloop": ("Crashing release (CrashLoopBackOff)", "kubernetes", ("rollback_release",)),
    "oom": ("Memory limit too low (OOMKilled)", "kubernetes", ("restore_memory_limit",)),
    "scaled_zero": ("Deployment scaled to zero", "kubernetes", ("restore_replicas",)),
}
FAULT_VALUES = {"bad_image": {"rollback_release": 1}, "crashloop": {"rollback_release": 2},
                "oom": {"restore_memory_limit": 32}, "scaled_zero": {"restore_replicas": 0}}
K8S_CATALOGUE = {
    "rollback_release": ("Roll back release", "Return the orders deployment to the approved release", "kubernetes", 2),
    "restore_memory_limit": ("Restore memory limit", "Set the orders memory limit back to the approved MiB", "kubernetes", 1),
    "restore_replicas": ("Restore replicas", "Scale the orders deployment back to the approved replica count", "kubernetes", 1),
}
K8S_TARGETS = {"rollback_release": "orders_release", "restore_memory_limit": "orders_memory_limit",
               "restore_replicas": "orders_replicas"}
K8S_SERVICE = {"id": SERVICE_ID, "name": "Orders on Kubernetes", "kind": "KIND DEPLOYMENT"}

# Pod states grouped into stable categories (ErrImagePull and ImagePullBackOff alternate, for example).
CATEGORIES = {"ImagePullBackOff": "image_pull", "ErrImagePull": "image_pull", "InvalidImageName": "image_pull",
              "CrashLoopBackOff": "crash", "Error": "crash", "CreateContainerError": "crash",
              "RunContainerError": "crash", "OOMKilled": "oom"}
SETTLE_SECONDS = float(os.environ.get("NEXUS_K8S_SETTLE_SECONDS", "150"))
POLL_SECONDS = float(os.environ.get("NEXUS_K8S_POLL_SECONDS", "1"))
REPAIR_SECONDS = 360          # live and sandbox repairs wait for pods; SQLite repairs keep their 4 s limit


class K8sSafetyError(RuntimeError):
    pass


_registered = False


def registered():
    return _registered


def register_kubernetes():
    """Add the Kubernetes faults, capabilities and service to the lab tables (idempotent)."""
    global _registered
    from . import workload
    if _registered:
        return
    workload.FAULTS.update(K8S_FAULTS)
    workload.CATALOGUE.update(K8S_CATALOGUE)
    workload.TARGETS.update(K8S_TARGETS)
    workload.SERVICES.append(K8S_SERVICE)
    workload.EDGES.append(("monitor", SERVICE_ID))
    _registered = True


def unregister_kubernetes():
    """Remove what register_kubernetes() added (used by tests)."""
    global _registered
    from . import workload
    for table, keys in ((workload.FAULTS, K8S_FAULTS), (workload.CATALOGUE, K8S_CATALOGUE),
                        (workload.TARGETS, K8S_TARGETS)):
        for key in keys:
            table.pop(key, None)
    if K8S_SERVICE in workload.SERVICES:
        workload.SERVICES.remove(K8S_SERVICE)
    if ("monitor", SERVICE_ID) in workload.EDGES:
        workload.EDGES.remove(("monitor", SERVICE_ID))
    _registered = False


def kubectl_binary():
    # Prefer Homebrew's kubectl over a cloud SDK wrapper that may try to log in elsewhere.
    configured = os.environ.get("NEXUS_KUBECTL")
    if configured:
        return configured
    for candidate in ("/opt/homebrew/bin/kubectl", "/usr/local/bin/kubectl"):
        if Path(candidate).is_file():
            return candidate
    return shutil.which("kubectl") or "kubectl"


def kubeconfig_path():
    return Path(os.environ.get("NEXUS_KUBECONFIG", f"~/.kube/{KUBECONFIG_NAME}")).expanduser()


MANAGED = "app.kubernetes.io/managed-by=autoops-nexus"


class KubeClient:
    """kubectl pinned to the practice kubeconfig and context, with the safety check."""

    def __init__(self):
        self.kubectl = kubectl_binary()
        self.config = kubeconfig_path()
        self.check_safety()

    # --- safety -----------------------------------------------------------------------------
    def run(self, *args, data=None, timeout=30):
        """Every call carries the pinned kubeconfig and context; there is no other way to call kubectl."""
        command = [self.kubectl, "--kubeconfig", str(self.config), "--context", CONTEXT, *args]
        try:
            done = subprocess.run(command, input=data, text=True, capture_output=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return 1, "", str(exc)
        return done.returncode, done.stdout, done.stderr

    def check_safety(self):
        if self.config.name != KUBECONFIG_NAME or not self.config.is_file():
            raise K8sSafetyError(f"Kubernetes is locked to ~/.kube/{KUBECONFIG_NAME}; not found at {self.config}.")
        code, out, err = self.run("config", "view", "--minify", "-o", "json", timeout=15)
        if code:
            raise K8sSafetyError(f"Could not read the {CONTEXT} context: {err.strip()}")
        view = json.loads(out)
        contexts = [row.get("name") for row in view.get("contexts", [])]
        servers = [row.get("cluster", {}).get("server", "") for row in view.get("clusters", [])]
        if contexts != [CONTEXT] or len(servers) != 1:
            raise K8sSafetyError(f"Kubernetes is locked to the {CONTEXT} context; found {contexts}.")
        host = urlsplit(servers[0]).hostname
        if host not in LOOPBACK:
            raise K8sSafetyError(f"The {CONTEXT} cluster must run on this machine; its server is {servers[0]}.")


def cleanup_stale_namespaces():
    """Delete namespaces left by an earlier Nexus run that stopped without cleaning up.

    Call once at startup, before any lab copy exists. Only namespaces that Nexus itself created
    (label managed-by=autoops-nexus and a nexus- name) on the kind-autoops cluster are touched.
    Assumes one Nexus per practice cluster.
    """
    client = KubeClient()
    code, out, err = client.run("get", "namespaces", "-l", MANAGED, "-o", "json")
    if code:
        raise RuntimeError(f"Could not list Nexus namespaces: {err.strip()}")
    stale = [row["metadata"]["name"] for row in json.loads(out).get("items", [])
             if row["metadata"]["name"].startswith("nexus-")]
    for name in stale:
        client.run("delete", "namespace", name, "--wait=false", timeout=30)
    return stale


class K8sWorkload(KubeClient):
    def __init__(self):
        super().__init__()
        self.namespace = f"nexus-{uuid4().hex[:10]}"
        self.spec = dict(BASELINE)
        self.closed = False
        self.apply(namespace=True)
        if not self.settle(expect_healthy=True):
            self.close()
            raise RuntimeError(f"The orders deployment in {self.namespace} did not become ready. "
                               "Is the kind cluster running and nginx:1.27 loaded into it?")

    # --- desired state ----------------------------------------------------------------------
    def manifests(self, namespace=False):
        image, command = RELEASES[self.spec["rollback_release"]]
        labels = {"app": APP, "app.kubernetes.io/managed-by": "autoops-nexus"}
        items = []
        if namespace:
            items.append({"apiVersion": "v1", "kind": "Namespace",
                          "metadata": {"name": self.namespace, "labels": {"app.kubernetes.io/managed-by": "autoops-nexus"}}})
            items.append({"apiVersion": "v1", "kind": "Service",
                          "metadata": {"name": APP, "namespace": self.namespace, "labels": labels},
                          "spec": {"selector": {"app": APP}, "ports": [{"port": 80, "targetPort": 80}]}})
        items.append({
            "apiVersion": "apps/v1", "kind": "Deployment",
            "metadata": {"name": APP, "namespace": self.namespace, "labels": labels},
            "spec": {
                "replicas": self.spec["restore_replicas"],
                # Recreate makes a bad release a real outage instead of a stuck rolling update.
                "strategy": {"type": "Recreate"},
                "selector": {"matchLabels": {"app": APP}},
                "template": {"metadata": {"labels": labels}, "spec": {
                    "terminationGracePeriodSeconds": 2,
                    "containers": [{
                        "name": APP, "image": image, "imagePullPolicy": "IfNotPresent", "command": command,
                        "ports": [{"containerPort": 80}],
                        "resources": {"limits": {"memory": f"{self.spec['restore_memory_limit']}Mi"}},
                        "readinessProbe": {"httpGet": {"path": "/", "port": 80}, "periodSeconds": 2},
                    }]}},
            },
        })
        return {"apiVersion": "v1", "kind": "List", "items": items}

    def apply(self, namespace=False):
        code, _out, err = self.run("apply", "-f", "-", data=json.dumps(self.manifests(namespace)), timeout=60)
        if code:
            raise RuntimeError(f"kubectl apply failed in {self.namespace}: {err.strip()}")

    # --- observation ------------------------------------------------------------------------
    def deployment(self):
        code, out, _err = self.run("get", "deployment", APP, "-n", self.namespace, "-o", "json")
        return json.loads(out) if not code else None

    def pods(self):
        code, out, _err = self.run("get", "pods", "-n", self.namespace, "-l", f"app={APP}", "-o", "json")
        return json.loads(out).get("items", []) if not code else []

    def values(self):
        deployment = self.deployment()
        if not deployment:
            return {key: -1 for key in BASELINE}
        container = deployment["spec"]["template"]["spec"]["containers"][0]
        release = next((key for key, (image, command) in RELEASES.items()
                        if container.get("image") == image and container.get("command") == command), -1)
        memory = container.get("resources", {}).get("limits", {}).get("memory", "")
        return {"rollback_release": release,
                "restore_memory_limit": int(memory[:-2]) if memory.endswith("Mi") and memory[:-2].isdigit() else -1,
                "restore_replicas": int(deployment["spec"].get("replicas", 0))}

    def baseline(self):
        return dict(BASELINE)

    def status(self):
        deployment = self.deployment() or {}
        desired = int(deployment.get("spec", {}).get("replicas", 0))
        info = deployment.get("status", {})
        reasons = []
        for pod in self.pods():
            for container in pod.get("status", {}).get("containerStatuses", []) or []:
                for state in (container.get("state", {}), container.get("lastState", {})):
                    for phase in ("waiting", "terminated"):
                        reason = (state.get(phase) or {}).get("reason")
                        if reason:
                            reasons.append(reason)
        found = {CATEGORIES[reason] for reason in reasons if reason in CATEGORIES}
        category = ("zero" if desired == 0 else "oom" if "oom" in found else "image_pull" if "image_pull" in found
                    else "crash" if "crash" in found else None)
        ready = int(info.get("readyReplicas", 0) or 0)
        return {"desired": desired, "ready": ready, "updated": int(info.get("updatedReplicas", 0) or 0),
                "category": category, "reasons": sorted(set(reasons))}

    def http(self):
        code, out, _err = self.run("get", "--raw", f"/api/v1/namespaces/{self.namespace}/services/{APP}:80/proxy/",
                                   timeout=10)
        return (200, True) if not code and "Welcome to nginx" in out else (503, False)

    def sample(self):
        state = self.status()
        status, served = self.http()
        healthy = state["desired"] > 0 and state["ready"] == state["desired"] and served
        return {"ok": healthy, "category": None if healthy else state["category"], "reasons": state["reasons"],
                "desired": state["desired"], "ready": state["ready"], "http_status": status}

    def fingerprint(self):
        state = self.status()
        healthy = state["desired"] > 0 and state["ready"] == state["desired"]
        return {"values": self.values(), "healthy": healthy, "category": None if healthy else state["category"]}

    # --- change -----------------------------------------------------------------------------
    def set(self, action, value):
        if action not in BASELINE:
            raise ValueError("Unknown Kubernetes capability")
        if action == "rollback_release" and value not in RELEASES:
            raise ValueError("Unknown release")
        self.spec[action] = int(value)
        self.apply()
        self.settle(expect_healthy=self.spec == BASELINE)

    def inject(self, name):
        for action, value in FAULT_VALUES[name].items():
            self.spec[action] = value
        self.apply()
        if not self.settle(expect_healthy=False):
            raise RuntimeError(f"The {name} fault did not show up in {self.namespace} in time.")

    def settle(self, expect_healthy):
        """Wait until the deployment is healthy, or (for a broken spec) until its failure is visible."""
        deadline = time.monotonic() + SETTLE_SECONDS
        while True:
            state = self.status()
            healthy = state["desired"] > 0 and state["ready"] == state["desired"] == state["updated"]
            if expect_healthy and healthy and self.http()[1]:
                return True
            if not expect_healthy and (state["category"] is not None) and state["ready"] < max(state["desired"], 1):
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(POLL_SECONDS)

    def close(self):
        if not self.closed:
            self.closed = True
            self.run("delete", "namespace", self.namespace, "--wait=false", timeout=30)

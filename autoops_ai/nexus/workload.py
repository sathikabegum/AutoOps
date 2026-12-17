"""Application-owned workload instances. Each twin owns independent connections and ports."""
import tempfile
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from uuid import uuid4

from .http_fixture import CONTROL, TARGET, Listener, probe
from .sqlite_fixture import CONTRACT, Workload
from .journal import digest
from . import k8s_fixture

FAULTS = {
    "read_only": ("SQLite writer is read-only", "sqlite", ("enable_writes",)),
    "lock": ("Maintenance transaction lock", "sqlite", ("release_maintenance_lock",)),
    "guard": ("Incorrect database guard", "sqlite", ("remove_fixture_guard",)),
    "page_cap": ("Restricted database page capacity", "sqlite", ("restore_page_cap",)),
    "listener": ("Stopped HTTP service", "http", ("restart_listener",)),
    "route": ("Incorrect gateway route", "http", ("restore_gateway_route",)),
    "readonly_guard": ("Read-only writer and database guard", "sqlite", ("enable_writes", "remove_fixture_guard")),
    "lock_guard": ("Maintenance lock and database guard", "sqlite", ("release_maintenance_lock", "remove_fixture_guard")),
    "listener_route": ("Stopped HTTP service and incorrect route", "http", ("restart_listener", "restore_gateway_route")),
    "ambiguous": ("Ambiguous write failure", "sqlite", ("release_maintenance_lock",)),
    "stale_alert": ("Healthy services with a stale alert", "alert", ()),
}
CATALOGUE = {
    "enable_writes": ("Enable writer", "Clear query_only on the owned SQLite connection", "sqlite", 1),
    "release_maintenance_lock": ("Release maintenance lock", "Roll back the idle maintenance transaction", "sqlite", 2),
    "remove_fixture_guard": ("Remove fixture guard", "Drop the registered write-blocking trigger", "sqlite", 1),
    "restore_page_cap": ("Restore page capacity", "Restore the approved SQLite page limit", "sqlite", 1),
    "restart_listener": ("Restart HTTP listener", "Start the owned fixture listener on its assigned loopback port", "http", 2),
    "restore_gateway_route": ("Restore gateway route", "Return the gateway upstream path to /health", "http", 1),
}
TARGETS = {key: target for key, (target, _) in CONTRACT.items()} | {
    "restart_listener": "fixture_listener", "restore_gateway_route": "gateway_route"
}
DEPENDENCIES = {
    "remove_fixture_guard": ("enable_writes", "release_maintenance_lock"),
    "restore_page_cap": ("release_maintenance_lock",),
    "restore_gateway_route": ("restart_listener",),
}
SERVICES = [
    {"id": "monitor", "name": "Probe runner", "kind": "LOCAL WORKER"},
    {"id": "gateway", "name": "API Gateway", "kind": "LOOPBACK HTTP"},
    {"id": "delivery", "name": "Order Service", "kind": "HTTP FIXTURE"},
    {"id": "http_control", "name": "HTTP Control", "kind": "LOOPBACK HTTP"},
    {"id": "sqlite", "name": "Orders Database", "kind": "SQLITE PRIMARY"},
    {"id": "db_control", "name": "Database Control", "kind": "SQLITE SENTINEL"},
]
EDGES = [("monitor", "gateway"), ("monitor", "sqlite"), ("monitor", "db_control"),
         ("gateway", "delivery"), ("gateway", "http_control")]


class Twin:
    def __init__(self):
        self.directory = tempfile.TemporaryDirectory(prefix="autoops-nexus-")
        self.db = Workload(Path(self.directory.name), 0)
        self.route = "/health"
        self.listeners = []
        self.generation = 0
        self.mask_lock = False
        self.route_prefix = "/" + uuid4().hex

        def fixture(body):
            return self.listener(lambda path: (200, body) if path == self.route_prefix + "/health" else (404, b"missing"))

        self.k8s = None
        try:
            self.target = fixture(TARGET)
            self.control = fixture(CONTROL)
            self.gateway = self.listener(self.forward)
            if k8s_fixture.registered():
                self.k8s = k8s_fixture.K8sWorkload()
        except BaseException:
            self.close()
            raise

    def listener(self, resolve):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_GET(self):
                status, data = resolve(self.path)
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        listener = Listener(Handler)
        self.listeners.append(listener)
        listener.start()
        return listener

    def forward(self, path):
        if path == "/orders":
            return probe(self.target.port, self.route_prefix + self.route, .18)
        if path == "/control":
            return probe(self.control.port, self.route_prefix + "/health", .18)
        return 404, b"unknown route"

    def close(self):
        if self.k8s:
            self.k8s.close()
        for listener in reversed(self.listeners):
            listener.stop()
        self.db.close()
        self.directory.cleanup()

    def values(self):
        values = self.db.values() | {
            "restart_listener": int(self.target.server is None),
            "restore_gateway_route": int(self.route != "/health"),
        }
        return values | self.k8s.values() if self.k8s else values

    def baseline(self):
        baseline = self.db.expected_baselines() | {"restart_listener": 0, "restore_gateway_route": 0}
        return baseline | self.k8s.baseline() if self.k8s else baseline

    def fingerprint(self):
        primary = self.db.writer.execute("SELECT id, hex(payload) FROM records ORDER BY id").fetchall()
        control = self.db.control.execute("SELECT value FROM pins ORDER BY value").fetchall()
        http_control = probe(self.control.port, self.route_prefix + "/health", .18)
        http_target = probe(self.target.port, self.route_prefix + "/health", .18)
        state = {"schema": self.db.guard(), "states": self.values(), "primary": primary, "control": control,
                 "http": [(code, body.hex()) for code, body in (http_target, http_control)],
                 "route": self.route, "masked_lock": self.mask_lock}
        if self.k8s:
            state["kubernetes"] = self.k8s.fingerprint()
        return digest(state)

    def set(self, action, value):
        if action in CONTRACT:
            self.db.set_state(action, value)
        elif action == "restart_listener":
            (self.target.stop if value else self.target.start)()
        elif action == "restore_gateway_route":
            self.route = "/unmapped" if value else "/health"
        elif self.k8s and action in k8s_fixture.K8S_CATALOGUE:
            self.k8s.set(action, value)
        else:
            raise ValueError("Unknown owned capability")
        self.generation += 1

    def inject(self, name):
        self.mask_lock = name == "ambiguous"
        if name in k8s_fixture.K8S_FAULTS:
            if not self.k8s:
                raise ValueError("Kubernetes is not enabled for this lab")
            self.k8s.inject(name)
            self.generation += 1
            return
        actions = FAULTS[name][2]
        for action in ("restore_page_cap", "remove_fixture_guard", "release_maintenance_lock",
                       "enable_writes", "restore_gateway_route", "restart_listener"):
            if action in actions:
                value = self.db.writer.execute("PRAGMA page_count").fetchone()[0] if action == "restore_page_cap" else 1
                self.set(action, value)

    def observe(self, action):
        if action == "release_maintenance_lock" and self.mask_lock:
            return None
        return {"observed": self.values()[action], "baseline": self.baseline()[action], "target": TARGETS[action]}

    def sample(self):
        results = {}

        def measured(service, check, ok):
            start = time.monotonic()
            value = check()
            results[service] = {"ok": ok(value), "ms": round((time.monotonic() - start) * 1000, 2)}
            return value

        database = measured("sqlite", self.db.probe, lambda x: x["primary_ok"] and x["primary_sentinel_ok"])
        results["db_control"] = {"ok": database["control_ok"], "ms": None}
        read_target = measured("delivery", lambda: probe(self.target.port, self.route_prefix + "/health", .18), lambda x: x == (200, TARGET))
        read_gateway = measured("gateway", lambda: probe(self.gateway.port, "/orders", .3), lambda x: x == (200, TARGET))
        read_control = measured("http_control", lambda: probe(self.gateway.port, "/control", .3), lambda x: x == (200, CONTROL))
        results["monitor"] = {"ok": True, "ms": None}
        sample = {
            "at": time.time(), "services": results,
            "sqlite": database,
            "http": {"direct_status": read_target[0], "gateway_status": read_gateway[0], "control_status": read_control[0],
                     "delivery_ok": results["delivery"]["ok"], "gateway_ok": results["gateway"]["ok"],
                     "control_ok": results["http_control"]["ok"]},
        }
        if self.k8s:
            sample["kubernetes"] = measured(k8s_fixture.SERVICE_ID, self.k8s.sample, lambda x: x["ok"])
        return sample

    @staticmethod
    def verified(sample):
        return all(result["ok"] for result in sample["services"].values())

"""Incident orchestration for the local, single-operator lab."""
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager
import json
import queue
import random
import subprocess
import threading
import time
from uuid import uuid4

from .agents.coordinator import Coordinator
from .k8s_fixture import K8S_CATALOGUE, REPAIR_SECONDS
from .journal import Journal, canonical, digest, verify_events
from .opsforge import (CAPABILITIES, FRESH_SECONDS, POLICY, SCOPE, candidate, compile_plan, diagnostic,
                       make_step, reference)
from .workload import CATALOGUE, EDGES, FAULTS, SERVICES, TARGETS, Twin

PIPELINE = [
    ("monitor", "Monitoring"), ("detect", "Anomaly detection"), ("probe", "Evidence gathering"),
    ("diagnose", "Root-cause analysis"), ("sla", "SLA prioritisation"), ("plan", "Candidate planning"), ("compile", "Plan compilation"),
    ("policy", "Policy validation"), ("sandbox", "Sandbox verification"), ("approve", "Human approval"),
    ("execute", "Execution"), ("verify", "Functional verification"), ("memory", "Memory admission"),
]
STOP_SECONDS = 4
APPROVAL_SECONDS = 180
MAX_PROBES = 6


class LabError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise LabError(message)


@contextmanager
def twin():
    workload = Twin()
    try:
        yield workload
    finally:
        workload.close()


def repair(workload, plan, stopped, notify):
    start = time.monotonic()
    # Kubernetes steps wait for pods to roll out, so they get a longer limit than the in-process fixtures.
    limit = REPAIR_SECONDS if any(step["action"] in K8S_CATALOGUE for step in plan["steps"]) else STOP_SECONDS
    applied = []
    rollback = "ready"
    final = None
    failure = None
    try:
        for step in plan["steps"]:
            require(not stopped.is_set() and time.monotonic() - start < limit, "Execution stopped or timed out.")
            action = step["action"]
            require(workload.values()[action] == step["expected"], "A runtime precondition changed.")
            workload.set(action, step["desired"])
            applied.append(step)
            notify("mutation", {"action": action, "from": step["expected"], "to": step["desired"]})
            interim = workload.sample()
            require(interim["sqlite"]["control_ok"] and interim["sqlite"]["primary_sentinel_ok"]
                    and interim["http"]["control_ok"], "A sentinel or independent control failed during repair.")
        final = workload.sample()
        require(not stopped.is_set() and time.monotonic() - start < limit, "Execution stopped or timed out.")
        require(workload.verified(final), "Functional verification failed.")
        require(workload.verified(workload.sample()), "The repeat functional verification failed.")
        require(not stopped.is_set() and time.monotonic() - start < limit, "Execution stopped or timed out.")
        notify("oracle", final)
    except Exception as err:
        failure = str(err)
        attempted = []
        for step in reversed(applied):
            try:
                workload.set(step["action"], step["rollback"])
                attempted.append(step["action"])
            except Exception as rollback_error:
                failure += f" Rollback error: {rollback_error}"
        rollback = "restored" if len(attempted) == len(applied) else "incomplete"
        if applied:
            notify("rollback", {"restored": attempted, "state": rollback})
        final = workload.sample()
    return {"passed": failure is None, "error": failure, "rollback": rollback, "final": final,
            "mutations": [{"action": step["action"], "expected": step["expected"], "desired": step["desired"]}
                          for step in applied],
            "duration_ms": round((time.monotonic() - start) * 1000, 2)}


class Runtime:
    def __init__(self, path, model_runner=None, telemetry_interval=1.25):
        self.owner = ThreadPoolExecutor(max_workers=1, thread_name_prefix="nexus-live")
        self.stop = threading.Event()
        self.closed = threading.Event()
        self.commands = threading.Lock()
        self.change = threading.Condition()
        self.serial = 0
        self.view = "{}"
        self.runner = model_runner
        self.telemetry_interval = telemetry_interval
        self.owner.submit(self.setup, path).result()
        self.monitor = threading.Thread(target=self.poll, daemon=True)
        self.monitor.start()

    def setup(self, path):
        self.journal = Journal(path)
        self.live = Twin()
        self.environment = f"local-{uuid4().hex[:8]}"
        self.incident = None
        self.challenge = False
        self.mode = "local" if self.runner else "offline"
        self.telemetry = []
        self.current = None
        self.error = None
        self.busy = None
        self.agents = Coordinator(self)
        self.tick()

    def close(self):
        self.closed.set()
        self.stop.set()
        with self.change:
            self.change.notify_all()
        self.monitor.join(timeout=2)
        self.owner.submit(self.shutdown).result()
        self.owner.shutdown()

    def shutdown(self):
        self.live.close()
        self.journal.db.close()

    def poll(self):
        while not self.closed.wait(self.telemetry_interval):
            if not self.commands.locked():
                self.owner.submit(self.tick).result()

    def tick(self):
        try:
            self.measure()
        except Exception as exc:
            self.error = f"Telemetry collection failed: {exc}"
        if hasattr(self, "agents"):
            try:
                self.agents.sla.watch()
            except Exception as exc:
                self.error = f"SLA check failed: {exc}"
        self.publish()

    def measure(self):
        self.current = self.live.sample()
        self.telemetry = [*self.telemetry[-39:], self.current]
        return self.current

    def snapshot(self):
        incident = self.incident or {}
        return {"services": self.current["services"] if self.current else {}, "telemetry": self.current,
                "status": incident.get("status", "healthy"), "mode": self.mode}

    def event(self, kind, summary, **data):
        incident = self.incident
        if incident:
            row = self.journal.write(incident["id"], kind, {"summary": summary, **data}, self.snapshot())
            incident["events"].append(row)
        self.publish()

    def stage(self, key, status, summary, began=None, **extra):
        self.incident["stages"][key] = {"status": status, "summary": summary,
                                        "duration_ms": round((time.monotonic() - began) * 1000, 2) if began else None,
                                        **extra}

    def publish(self):
        memory = self.journal.memories()
        incident = self.incident
        if incident:
            incident = {**incident, "events": incident["events"][-120:]}
        data = {
            "environment": self.environment, "serial": self.serial + 1, "mode": self.mode,
            "model_available": bool(self.runner), "challenge": self.challenge,
            "sample": self.current, "telemetry": self.telemetry, "incident": incident,
            "services": SERVICES, "edges": EDGES, "pipeline": PIPELINE,
            "scenarios": [{"id": key, "title": value[0], "target": value[1], "compound": len(value[2]) > 1}
                          for key, value in FAULTS.items()],
            "catalogue": [{"action": key, "label": value[0], "effect": value[1], "target": TARGETS[key],
                           "segment": value[2]} for key, value in CATALOGUE.items()],
            "busy": self.busy, "error": self.error, "stopped": self.stop.is_set(),
            "agents": self.agents.describe() if hasattr(self, "agents") else [],
            "history": self.history(), "memory": memory, "trust": self.journal.trust_scores(),
            "policy": POLICY, "capabilities": CAPABILITIES,
        }
        with self.change:
            self.serial += 1
            self.view = canonical(data)
            self.change.notify_all()

    def history(self):
        rows = []
        for entry in self.journal.history():
            events = self.journal.events(entry["incident"])
            tail = events[-1]
            finished = next((e["detail"]["certificate"] for e in reversed(events)
                             if e["kind"] == "record_issued"), None)
            rows.append({"id": entry["incident"], "at": entry["at"], "status": tail["snapshot"]["status"],
                         "events": len(events), "scenario": next((e["detail"].get("scenario") for e in events if e["kind"] == "fault_injected"), None),
                         "recovery_ms": finished["outcome"]["duration_ms"] if finished else None,
                         "verified": finished["outcome"]["passed"] if finished else False})
        return rows

    def command(self, name, payload, async_job=False):
        if name == "stop":
            self.stop.set()
            return {"stopped": True}
        require(self.commands.acquire(blocking=False), "Another operator command is running. Try again.")
        def task():
            self.busy = name
            self.error = None
            try:
                result = getattr(self, "do_" + name)(payload)
                return result or {"ok": True}
            except LabError as exc:
                self.error = str(exc)
                raise
            except Exception as exc:
                self.error = f"{name} failed: {exc}"
                raise
            finally:
                self.busy = None
                try:
                    self.publish()
                finally:
                    self.commands.release()

        future = self.owner.submit(task)
        return None if async_job else future.result()

    def read(self, fn, *args):
        return self.owner.submit(fn, *args).result()

    def do_settings(self, payload):
        if "mode" in payload:
            mode = payload["mode"]
            require(mode == "offline" or (mode == "local" and self.runner), "The local model is unavailable.")
            self.mode = mode
        if "challenge" in payload:
            require(type(payload["challenge"]) is bool, "Challenge setting must be a boolean.")
            self.challenge = payload["challenge"]

    def active(self):
        require(self.incident and self.incident["status"] not in {"recovered", "reset"}, "Start an active experiment first.")
        require(not self.stop.is_set(), "The execution gate is stopped. Restore the baseline to resume.")
        return self.incident

    def do_start(self, payload):
        require(not self.incident or self.incident["status"] in {"reset", "recovered"}, "Restore baseline before starting another incident.")
        require(not self.stop.is_set(), "Restore the baseline after an emergency stop.")
        scenario = payload.get("scenario")
        target = payload.get("target", "any")
        compound = payload.get("compound")
        if scenario == "random":
            choices = [name for name, (_, domain, actions) in FAULTS.items()
                       if target in ("any", domain) and (compound is None or (len(actions) > 1) == compound)]
            require(choices, "No fault matches the selected scope.")
            scenario = random.choice(choices)
        require(isinstance(scenario, str) and scenario in FAULTS, "Choose a supported fault.")
        require(target in ("any", FAULTS[scenario][1]), "The fault does not target the selected workload.")
        require(compound is None or (len(FAULTS[scenario][2]) > 1) == compound, "The fault does not match the selected mode.")
        start = time.monotonic()
        require(self.live.verified(self.measure()), "A healthy initial workload is required.")
        self.incident = {
            "id": f"NX-{uuid4().hex[:8].upper()}", "status": "healthy", "severity": "info", "events": [],
            "stages": {}, "evidence": [], "diagnosis": None, "proposal": None, "compilation": None,
            "branches": [], "recommendation": None, "approval": None, "certificate": None,
            "fingerprint": None, "fault": scenario, "lookup": None, "check": None, "probes": 0,
            "opened_at": time.time(), "sla": None,
        }
        incident = self.incident
        self.stage("monitor", "done", "Baseline functional checks passed.", start, tools=["SQLite rollback probe", "Loopback GET probes"])
        self.event("baseline", "Healthy local baseline verified")
        self.live.inject(scenario)
        incident["fingerprint"] = self.live.fingerprint()
        incident["status"] = "investigating"
        sample = self.measure()
        self.event("fault_injected", "Owned fault fixture applied", scenario=scenario, fingerprint=incident["fingerprint"])
        live_anomaly = not self.live.verified(sample)
        incident["severity"] = "high" if live_anomaly else "info"
        self.stage("detect", "done", "Functional failure observed." if live_anomaly else "Live checks passed despite the stale alert.",
                   start, tools=["Compare functional checks to healthy baseline"])
        summary = f"Observed {sample['sqlite']['error'] or 'SQLite success'}, gateway HTTP {sample['http']['gateway_status']}"
        kube = sample.get("kubernetes")
        if kube:
            summary += (", Kubernetes healthy" if kube["ok"] else
                        f", Kubernetes {', '.join(kube['reasons']) or kube['category'] or 'not ready'} "
                        f"({kube['ready']}/{kube['desired']} ready)")
        self.capture("functional", sample, summary)
        self.event("anomaly", "Functional regression observed" if live_anomaly else "Stale alert contradicted by live functional checks")
        self.update_diagnosis()

    def capture(self, probe, data, summary):
        incident = self.incident
        row = {"id": f"{incident['id']}-E{len(incident['evidence']) + 1:02}",
               "probe": probe, "at": time.time(), "generation": self.live.generation, "data": data, "summary": summary}
        incident["evidence"].append(row)
        return row

    def update_diagnosis(self):
        began = time.monotonic()
        incident = self.incident
        previous = incident["diagnosis"]
        result = diagnostic(incident["evidence"])
        incident["diagnosis"] = result
        incident["status"] = "planning" if result["safe"] else "investigating" if result["probes"] else "abstained"
        self.stage("diagnose", "done" if result["safe"] else "waiting", result["verdict"], began,
                   inputs=[row["id"] for row in incident["evidence"]],
                   tools=["Deterministic candidate-set reduction"])
        self.event("hypotheses", result["verdict"], before=previous["count"] if previous else None,
                   after=result["count"], forecast=result["forecast"], previous_forecast=previous["forecast"] if previous else None)
        self.agents.sla.run()

    def do_probe(self, payload):
        incident = self.active()
        require(not self.busy or self.busy in ("probe", "investigate", "autopilot"), "Finish the current stage first.")
        options = incident["diagnosis"]["probes"]
        key = payload.get("probe") or (options[0]["id"] if options else None)
        require(isinstance(key, str) and any(row["id"] == key for row in options), "Choose an available diagnostic probe.")
        require(incident["probes"] < MAX_PROBES, "Diagnostic probe budget exhausted.")
        began = time.monotonic()
        result = self.live.observe(key)
        row = self.capture(key, result, CATALOGUE[key][0] + (" binding observed" if result else " binding unavailable"))
        incident["probes"] += 1
        self.stage("probe", "done" if result else "blocked", row["summary"], began,
                   tools=[f"observe({key})"], outputs=[row["id"]])
        self.event("evidence", row["summary"], evidence=row)
        self.update_diagnosis()

    def do_investigate(self, payload):
        incident = self.active()
        deadline = time.monotonic() + 2
        while incident["diagnosis"]["probes"] and not incident["diagnosis"]["safe"] and not self.stop.is_set():
            if incident["probes"] >= MAX_PROBES or time.monotonic() >= deadline:
                incident["status"] = "abstained"
                self.event("abstained", "The bounded diagnostic budget ended without a supported repair")
                return
            self.do_probe({})
        if not self.stop.is_set():
            self.do_propose({})

    def do_refresh(self, _payload):
        incident = self.active()
        require(incident["status"] != "execution_failed", "Restore baseline after a failed live execution.")
        self.invalidate("Evidence refreshed")
        incident.update(evidence=[], probes=0, diagnosis=None, proposal=None, compilation=None, branches=[],
                        recommendation=None, fingerprint=self.live.fingerprint(), status="investigating", lookup=None)
        self.capture("functional", self.measure(), "Fresh functional checks")
        self.event("observations_refreshed", "Functional evidence refreshed")
        self.update_diagnosis()

    def do_propose(self, _payload):
        incident = self.active()
        start = time.monotonic()
        incident["proposal"] = candidate(incident["evidence"])
        incident["compilation"] = None
        self.stage("plan", "done", "Evidence-grounded deterministic proposal created." if incident["proposal"]["steps"] else
                   "The planner abstained.", start, tools=["Observable-evidence planner"], provider="Deterministic")
        self.event("proposal", self.incident["stages"]["plan"]["summary"], plan=incident["proposal"])

    def do_step(self, payload):
        incident = self.active()
        action = payload.get("action")
        require(isinstance(action, str) and action in CATALOGUE, "Choose a listed capability.")
        return make_step(action, incident["evidence"], [])

    def validate(self, plan):
        incident = self.active()
        return compile_plan(plan, incident["evidence"], self.live.values(), self.live.baseline(), self.live.generation)

    def do_compile(self, payload):
        incident = self.active()
        plan = payload.get("plan", incident["proposal"])
        start = time.monotonic()
        result = self.validate(plan)
        if incident["approval"] and incident["approval"]["hash"] != result["compiled_hash"]:
            self.invalidate("A different draft was submitted for compilation.")
        incident["compilation"] = result
        self.stage("compile", "done" if result["ok"] else "blocked", "Plan compiled." if result["ok"] else
                   "Compiler rejected the plan.", start, tools=["OpsForge", "TopologicalSorter"],
                   inputs=[row["id"] for row in incident["evidence"]])
        self.stage("policy", "done" if result["ok"] else "blocked", POLICY)
        self.event("compiled", incident["stages"]["compile"]["summary"], result=result)
        return result

    def model_plan(self, evidence, feedback=None):
        began = time.monotonic()
        if self.mode != "local":
            return None, {"provider": None, "error": "Offline mode. Live model inference was skipped."}
        instructions = (
            'Return only JSON {"steps": [...]}. Each step has id, action, target, expected, desired, rollback, evidence '
            '(array of cited observation IDs), depends_on (array of step IDs). Use only the supplied catalogue and '
            "observable evidence, with rollback equal to expected and values as integers. Use empty steps when uncertain."
        )
        if feedback:
            # Only retries get this sentence, so a first proposal is requested exactly as before.
            instructions += (" Your previous plan was rejected by the verifier. Fix every item in "
                             "previous_attempt.problems; remove any step whose code is UNNECESSARY.")
        request = {"instructions": instructions, "evidence": canonical({"evidence": evidence, "catalogue": TARGETS,
                                  "requirements": "Database guard removal requires a writable, unlocked writer.",
                                  **({"previous_attempt": feedback} if feedback else {})}),
                   "maxTokens": 720}
        provider = "Apple Foundation Models"
        try:
            result = subprocess.run([self.runner], input=canonical(request) + "\n", text=True,
                                    capture_output=True, timeout=20, check=True)
            response = json.loads(result.stdout)
            # Runners may name themselves (the Groq runner does). The Apple runner does not.
            provider = response.get("provider") or provider
            require(not response.get("error"), response.get("error"))
            raw = response["content"]
            counts = [response.get(key) for key in ("returnedTokens", "promptTokens", "instructionTokens")]
            meta = {"provider": provider, "model": response.get("model"), "tokens": counts[0],
                    "prompt_tokens": counts[1], "instruction_tokens": counts[2],
                    "total_tokens": sum(counts) if all(type(value) is int for value in counts) else None,
                    "duration_ms": round((time.monotonic() - began) * 1000, 2), "raw": raw}
            try:
                return json.loads(raw), meta
            except (TypeError, ValueError):
                return None, meta | {"error": "The model response did not parse as an exact JSON plan."}
        except (LabError, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
            return None, {"provider": provider, "error": str(exc),
                          "duration_ms": round((time.monotonic() - began) * 1000, 2)}

    def branch(self, branch_id, scenario, expected, compilation, out):
        def notify(kind, detail):
            out.put((branch_id, kind, detail))

        with twin() as branch:
            branch.inject(scenario)
            fingerprint = branch.fingerprint()
            start = branch.sample()
            notify("branch_started", {"fingerprint": fingerprint, "before": start, "equivalent": fingerprint == expected})
            if fingerprint != expected:
                return {"passed": False, "error": "Starting state was not equivalent.", "final": start, "mutations": []}
            if compilation:
                return repair(branch, compilation, self.stop, notify)
            return {"passed": False, "error": "No intervention was applied.", "final": branch.sample(),
                    "mutations": [], "duration_ms": None, "rollback": "not required"}

    def do_compare(self, payload):
        incident, evidence, scenario, observed, started = self.begin_sandbox()
        model, model_meta = self.model_plan(evidence)
        self.record_model(model, model_meta, evidence)
        specs = [
            ("direct", "Direct model", model, model_meta),
            ("grounded", "Evidence-grounded", candidate(evidence), {"provider": "Observable-evidence planner", "tokens": 0}),
            ("reference", "Deterministic reference", reference(evidence), {"provider": "Allowlisted runbook", "tokens": 0}),
        ]
        if "plan" in payload:
            specs.append(("manual", "Judge plan", payload["plan"], {"provider": "Local operator", "tokens": 0}))
        specs.append(("observe", "Observation", None, {"provider": "No intervention", "tokens": 0}))
        self.run_sandbox(incident, specs, scenario, observed, started)

    def begin_sandbox(self):
        incident = self.active()
        self.invalidate("New branch comparison")
        incident["recommendation"] = None
        incident["status"] = "sandbox"
        started = time.monotonic()
        evidence = incident["evidence"]
        scenario = incident["fault"]
        observed = self.live.fingerprint()
        require(observed == incident["fingerprint"], "The live state changed. Refresh evidence before comparing.")
        self.stage("sandbox", "running", "Preparing isolated clones and candidates.")
        self.event("comparison_started", "Preparing isolated branches", fingerprint=observed)
        return incident, evidence, scenario, observed, started

    def record_model(self, model, model_meta, evidence):
        if self.mode == "local":
            self.stage("plan", "done" if model is not None else "blocked", model_meta.get("error", "Live model returned a proposal."),
                       provider=model_meta["provider"], tokens=model_meta.get("tokens"),
                       inputs=[row["id"] for row in evidence], tools=[f"{model_meta.get('provider') or 'Model'} runner"])
            self.event("model_proposal", self.incident["stages"]["plan"]["summary"], metadata=model_meta, plan=model)

    def run_sandbox(self, incident, specs, scenario, observed, started):
        incident["branches"] = []
        messages = queue.SimpleQueue()
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="nexus-branch") as pool:
            futures = {}
            for key, title, plan, metadata in specs:
                compiled = self.validate(plan) if plan is not None else None
                # JSON null with a malformed provider response is skipped with the exact parsing reason.
                status = "queued" if key == "observe" or (compiled and compiled["ok"]) else (
                    "rejected" if compiled else "unavailable")
                record = {"id": key, "title": title, "status": status, "compilation": compiled,
                          "provenance": metadata, "timeline": [], "outcome": None, "fingerprint": None,
                          "before": None, "equivalent": None}
                incident["branches"].append(record)
                if status == "queued" and not self.stop.is_set():
                    futures[pool.submit(self.branch, key, scenario, observed, compiled["compiled"] if compiled else None, messages)] = record
            self.event("branches_queued", "Candidates validated and queued", branches=incident["branches"])
            while futures:
                done, _ = wait(futures, timeout=.05, return_when=FIRST_COMPLETED)
                while not messages.empty():
                    key, kind, detail = messages.get()
                    branch = next(row for row in incident["branches"] if row["id"] == key)
                    branch["timeline"].append({"kind": kind, "detail": detail})
                    if kind == "branch_started":
                        branch.update(status="running", **detail)
                    self.event(kind, f"{branch['title']}: {kind.replace('_', ' ')}", branch=key, **detail)
                for future in done:
                    branch = futures.pop(future)
                    try:
                        outcome = future.result()
                    except Exception as exc:
                        outcome = {"passed": False, "error": str(exc), "mutations": []}
                    branch["outcome"] = outcome
                    branch["status"] = "verified" if outcome["passed"] else "observed" if branch["id"] == "observe" else "failed"
                    self.event("branch_finished", f"{branch['title']}: {branch['status']}", branch=branch)
        require(self.live.fingerprint() == observed, "Branch isolation invariant failed.")
        eligible = [row for row in incident["branches"] if row["status"] == "verified" and row["equivalent"]]
        def rank(row):
            # Branches built from a model answer carry that answer's inference cost.
            model_based = row["id"] == "direct" or row["provenance"].get("model_derived")
            token_cost = row["provenance"].get("total_tokens") if model_based else 0
            return (len(row["outcome"]["mutations"]), token_cost if token_cost is not None else float("inf"),
                    row["id"] != "reference", row["outcome"]["duration_ms"])

        eligible.sort(key=rank)
        incident["recommendation"] = eligible[0]["id"] if eligible and not self.stop.is_set() else None
        incident["status"] = "awaiting approval" if incident["recommendation"] else "abstained"
        self.stage("sandbox", "done" if eligible else "blocked", f"{len(eligible)} candidates verified.", started,
                   tools=["Reconstruct owned twin", "Check equivalent fingerprint", "Run recovery oracle"])
        self.event("comparison_finished", "Live workload remained unchanged during comparison",
                   recommended=incident["recommendation"], candidates=len(eligible))

    def invalidate(self, reason):
        incident = self.incident
        if incident["approval"]:
            incident["approval"] = None
            self.stage("approve", "waiting", reason)
            self.event("approval_invalidated", reason)

    def selected(self, key):
        return next((branch for branch in self.incident["branches"] if branch["id"] == key), None)

    def authorize(self, branch, plan_hash, fingerprint):
        require(branch and branch["status"] == "verified" and branch["equivalent"],
                "The selected candidate needs an equivalent, verified sandbox run.")
        compiled = branch["compilation"]
        require(plan_hash == compiled["compiled_hash"] and fingerprint == branch["fingerprint"],
                "The approval request does not match the exact sandbox result.")
        require(fingerprint == self.live.fingerprint(), "The current workload differs from the verified starting state.")
        latest = self.validate(compiled["original"])
        require(latest["ok"] and latest["compiled_hash"] == plan_hash, "Fresh OpsForge validation no longer matches this plan.")
        return latest

    def do_review(self, payload):
        incident = self.active()
        decision = payload.get("decision")
        require(decision in ("approve", "reject", "modify"), "Choose an approval decision.")
        branch = self.selected(payload.get("branch"))
        require(branch is not None, "Select a candidate from this comparison.")
        if decision != "approve":
            self.invalidate("Operator changed the approval decision.")
            self.stage("approve", "blocked", "Operator rejected this candidate." if decision == "reject" else "Operator requested modification.")
            self.event("approval_review", self.incident["stages"]["approve"]["summary"], decision=decision, branch=branch["id"])
            return
        fingerprint, plan_hash = payload.get("fingerprint"), payload.get("hash")
        self.authorize(branch, plan_hash, fingerprint)
        incident["approval"] = {"id": uuid4().hex, "branch": branch["id"], "hash": plan_hash,
                                "fingerprint": fingerprint, "incident": incident["id"], "environment": self.environment,
                                "generation": self.live.generation, "approver": "Local demo operator",
                                "at": time.time(),
                                "expires": time.time() + ((incident.get("sla") or {}).get("approval_seconds") or APPROVAL_SECONDS)}
        self.stage("approve", "done", "The operator approved the exact sandboxed plan and live state.")
        self.event("approved", self.incident["stages"]["approve"]["summary"], approval=incident["approval"])
        return incident["approval"]

    def do_execute(self, payload):
        incident = self.active()
        approval = incident["approval"]
        require(approval and payload.get("approval") == approval["id"], "An exact, active approval is required.")
        require(approval["environment"] == self.environment and approval["incident"] == incident["id"],
                "The approval belongs to another incident or environment.")
        if time.time() >= approval["expires"] or self.live.generation != approval["generation"]:
            self.invalidate("Approval expired or the observed state changed.")
            raise LabError("Approve the candidate again after revalidation.")
        branch = self.selected(approval["branch"])
        try:
            latest = self.authorize(branch, approval["hash"], approval["fingerprint"])
        except LabError:
            self.invalidate("The approved workload or plan changed.")
            raise
        incident.update(approval=None, status="executing")
        started = time.monotonic()
        self.stage("execute", "running", "Executing bounded local capability transitions.")
        self.event("execution_started", "Consumed one-time operator approval", approval=approval)

        def notify(kind, detail):
            self.measure()
            self.event(kind, f"Live {kind}: {detail.get('action', 'functional check')}", result=detail)

        outcome = repair(self.live, latest["compiled"], self.stop, notify)
        self.measure()
        final_fingerprint = self.live.fingerprint()
        if not outcome["passed"] and final_fingerprint != approval["fingerprint"]:
            outcome["rollback"] = "incomplete"
        incident["status"] = "recovered" if outcome["passed"] else "execution_failed"
        if outcome["passed"]:
            incident["severity"] = "info"
        self.stage("execute", "done" if outcome["passed"] else "blocked", outcome["error"] or "Local repair completed.", started,
                   tools=[action["action"] for action in outcome["mutations"]])
        self.stage("verify", "done" if outcome["passed"] else "blocked",
                   "Functional oracle and independent controls passed." if outcome["passed"] else outcome["error"],
                   tools=["SQLite transaction and sentinels", "Direct and routed HTTP response-body checks", "Repeat functional pass"])
        self.event("recovered" if outcome["passed"] else "execution_failed", self.incident["stages"]["verify"]["summary"],
                   outcome=outcome)
        evidence_ids = sorted({citation for step in latest["compiled"]["steps"] for citation in step["evidence"]})
        certificate = {
            "incident": incident["id"], "environment": self.environment, "issued": time.time(),
            "initial_fingerprint": approval["fingerprint"], "final_fingerprint": final_fingerprint,
            "evidence": [row for row in incident["evidence"] if row["id"] in evidence_ids or row["probe"] == "functional"],
            "original_hash": latest["original_hash"], "compiled_hash": latest["compiled_hash"],
            "policy": POLICY, "capabilities": CAPABILITIES, "checks": latest["checks"],
            "sandbox": branch, "approval": approval, "outcome": outcome,
            "journal_head": incident["events"][-1]["hash"],
        }
        certificate["hash"] = digest(certificate)
        incident["certificate"] = certificate
        self.event("record_issued", "Integrity-verifiable execution record issued", certificate=certificate)
        if outcome["passed"]:
            memory = {"incident": incident["id"], "environment": self.environment, "scope": SCOPE, "policy": POLICY,
                      "capabilities": CAPABILITIES, "at": certificate["issued"], "provenance": "verified local execution",
                      "fingerprint": certificate["initial_fingerprint"], "evidence": certificate["evidence"],
                      "actions": [step["action"] for step in latest["compiled"]["steps"]],
                      "plan": latest["compiled"], "oracle": outcome["final"], "certificate_hash": certificate["hash"],
                      "reused_from": incident["lookup"]["source"] if incident["lookup"] and
                                     incident["lookup"].get("plan") == latest["original"] else None}
            self.journal.remember(memory)
            self.stage("memory", "done", "Verified recovery admitted.", tools=["Functional result", "Control integrity", "Provenance"])
            self.event("memory_admitted", "Verified recovery admitted into local memory", source=memory["reused_from"])
        self.agents.after_execution(latest["compiled"], outcome)
        return certificate

    def do_autopilot(self, payload):
        return self.agents.run(payload)

    def do_retrieve(self, _payload):
        incident = self.active()
        diagnosis = incident["diagnosis"]
        actions = set(diagnosis["forecast"])
        hits = []
        selected = None
        now = time.time()
        for record in self.journal.memories():
            old = set(record["actions"])
            evidence_fresh = all(now - row["at"] <= FRESH_SECONDS and row["generation"] == self.live.generation
                                 for row in incident["evidence"])
            compatible = (record["scope"] == SCOPE and record["policy"] == POLICY and record["capabilities"] == CAPABILITIES)
            overlap = len(actions & old)
            same = actions == old and bool(old)
            reason = ("Ready for rebind and fresh sandbox" if diagnosis["safe"] and evidence_fresh and compatible and same
                      else "Policy, capability or environment profile mismatch" if not compatible
                      else "Current diagnosis needs fresh binding evidence" if not diagnosis["safe"] or not evidence_fresh
                      else "Observable action profile differs")
            is_match = diagnosis["safe"] and evidence_fresh and compatible and same
            hits.append({"source": record["incident"], "overlap": overlap, "union": len(actions | old),
                         "compatible": is_match, "reason": reason})
            if is_match and selected is None:
                selected = record
        hits.sort(key=lambda row: (not row["compatible"], -(row["overlap"] / max(1, row["union"]))))
        rebinding = None
        result = None
        if selected:
            rebinding = {"steps": [make_step(action, incident["evidence"], selected["actions"]) for action in selected["actions"]]}
            result = self.validate(rebinding)
        incident["lookup"] = {"hits": hits, "source": selected["incident"] if selected else None,
                              "plan": rebinding if result and result["ok"] else None, "validation": result}
        self.event("memory_lookup", "Memory candidates checked against current observations", result=incident["lookup"])
        return incident["lookup"]

    def do_reset(self, _payload):
        replacement = Twin()
        old, self.live = self.live, replacement
        old.close()
        self.stop.clear()
        self.measure()
        require(self.live.verified(self.current), "The replacement baseline did not verify.")
        if self.incident:
            self.invalidate("Environment restored to baseline.")
            self.incident["status"] = "reset"
            self.event("reset", "New healthy twin instantiated and checked")
        self.incident = None
        self.environment = f"local-{uuid4().hex[:8]}"
        return {"verified": True}

    def replay(self, key):
        rows = self.journal.events(key)
        require(rows, "No local incident with that identifier.")
        certificate = next((row["detail"]["certificate"] for row in reversed(rows) if row["kind"] == "record_issued"), None)
        certificate_ok = False
        if certificate:
            chain_event = next(row for row in rows if row["kind"] == "record_issued")
            certificate_ok = (certificate["journal_head"] == chain_event["previous"] and
                              digest({key: value for key, value in certificate.items() if key != "hash"}) == certificate["hash"])
        return {"id": key, "events": rows, "integrity": verify_events(rows),
                "certificate": certificate, "certificate_integrity": certificate_ok if certificate else None}

    def copilot(self, key, question):
        replay = self.replay(key)
        rows = replay["events"]
        text = question.casefold()
        def matching(*kinds):
            return [row for row in rows if row["kind"] in kinds]
        if any(word in text for word in ("reject", "unnecessary", "invalid", "plan a")):
            checks = matching("compiled", "branches_queued")
            latest = checks[-1:]
            messages = []
            for row in latest:
                analyses = [row["detail"]["result"]] if row["kind"] == "compiled" else [
                    branch["compilation"] for branch in row["detail"]["branches"] if branch["compilation"]]
                messages.extend(check["message"] for value in analyses for check in value["diagnostics"])
            statement = " ".join(dict.fromkeys(messages)) or "The recorded compiler checks contain no matching rejection."
        elif any(word in text for word in ("oracle", "verify", "recovery", "changed", "after")):
            latest = matching("oracle", "recovered", "execution_failed", "comparison_finished")[-2:]
            statement = "The oracle checks a rolled-back SQLite insert/read, data sentinels, direct and routed HTTP content, and independent controls. "
            statement += " ".join(row["detail"]["summary"] + "." for row in latest) or "Recovery has yet to be recorded."
        elif any(word in text for word in ("rule", "reference", "win")):
            latest = matching("comparison_finished")[-1:]
            preferred = latest[0]["detail"]["recommended"] if latest else None
            statement = (f"The comparison selected {preferred} after equivalence and functional checks. It ranks verified candidates by "
                         "mutation count and inference overhead, favoring the deterministic reference on a tie."
                         if preferred else "The journal contains no eligible recommended candidate.")
        else:
            latest = matching("anomaly", "hypotheses", "evidence")
            latest = [*matching("anomaly")[-1:], *latest[-3:]]
            statement = " ".join(dict.fromkeys(row["detail"]["summary"] + "." for row in latest)) or "No diagnostic observations were recorded."
            finding = next((row for row in reversed(latest) if row["kind"] == "hypotheses"), None)
            if finding and finding["detail"]["forecast"]:
                statement += " Current evidence points toward " + ", ".join(finding["detail"]["forecast"]) + "."
        references = [{"sequence": row["sequence"], "summary": row["detail"]["summary"]}
                      for row in {row["sequence"]: row for row in latest}.values()]
        return {"text": statement, "citations": references, "provider": "Deterministic journal query"}

    def analytics(self):
        stats = {"incidents": 0, "verified": 0, "abstentions": 0, "probes": 0,
                 "recovery_ms": [], "model_tokens": 0, "memory_reuses": 0,
                 "branches": {}, "rejections": {}, "scenarios": {}, "coverage": {"sqlite": 0, "http": 0, "controls": 0}}
        history = self.history()
        for incident in history:
            stats["incidents"] += 1
            stats["verified"] += int(incident["verified"])
            scenario = stats["scenarios"].setdefault(incident["scenario"] or "unknown", {"incidents": 0, "verified": 0})
            scenario["incidents"] += 1
            scenario["verified"] += int(incident["verified"])
            if incident["verified"]:
                stats["recovery_ms"].append(incident["recovery_ms"])
                for key in stats["coverage"]:
                    stats["coverage"][key] += 1
            events = self.journal.events(incident["id"])
            stats["abstentions"] += int(any(row["snapshot"]["status"] == "abstained" for row in events))
            for event in events:
                detail, kind = event["detail"], event["kind"]
                stats["probes"] += int(kind == "evidence")
                if kind == "compiled":
                    for issue in detail["result"]["diagnostics"]:
                        code = issue["code"]
                        stats["rejections"][code] = stats["rejections"].get(code, 0) + 1
                if kind == "model_proposal":
                    tokens = detail["metadata"]
                    stats["model_tokens"] += sum(tokens.get(field) or 0 for field in ("tokens", "prompt_tokens", "instruction_tokens"))
                if kind == "memory_admitted":
                    stats["memory_reuses"] += int(bool(detail["source"]))
                if kind == "branches_queued":
                    for branch in detail["branches"]:
                        planner = stats["branches"].setdefault(branch["id"], {"attempts": 0, "verified": 0, "rejected": 0, "unavailable": 0})
                        planner["attempts"] += 1
                        for status in ("rejected", "unavailable"):
                            planner[status] += int(branch["status"] == status)
                if kind == "branch_finished" and detail["branch"]["status"] == "verified":
                    stats["branches"][detail["branch"]["id"]]["verified"] += 1
        return stats

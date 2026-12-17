"""Evidence reduction, typed remediation plans and OpsForge validation."""
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from itertools import combinations
import time

from .journal import digest
from .workload import CATALOGUE, DEPENDENCIES, TARGETS

POLICY = "local-repair/1"
CAPABILITIES = "nexus-catalogue/1"
SCOPE = "owned-local-twin"
FRESH_SECONDS = 900
VERIFY = ["SQLite transaction and primary sentinel", "SQLite independent control",
          "Direct HTTP response body and gateway delivery", "HTTP independent control"]
ACTION_ORDER = tuple(CATALOGUE)
# Kubernetes pod categories and the capability that addresses each (only used when Kubernetes is enabled).
K8S_VISIBLE = {"image_pull": "rollback_release", "crash": "rollback_release", "oom": "restore_memory_limit",
               "zero": "restore_replicas"}


def order():
    """Capabilities in catalogue order. Read at call time, so optional segments can be registered later."""
    return tuple(CATALOGUE)


def segment(name):
    return tuple(action for action in order() if CATALOGUE[action][2] == name)


@dataclass(frozen=True)
class Step:
    id: str
    action: str
    target: str
    expected: int
    desired: int
    rollback: int
    evidence: tuple[str, ...]
    depends_on: tuple[str, ...]


def diagnostic(evidence):
    sample = evidence[0]["data"]
    sql, http = sample["sqlite"], sample["http"]
    kube = sample.get("kubernetes")
    sql_actions = segment("sqlite")
    http_actions = segment("http")
    if not sql["primary_ok"]:
        visible = {
            "SQLITE_READONLY": "enable_writes", "SQLITE_BUSY": "release_maintenance_lock",
            "SQLITE_CONSTRAINT_TRIGGER": "remove_fixture_guard", "SQLITE_FULL": "restore_page_cap",
        }.get(sql["error"])
        actions = sql_actions
    elif not http["gateway_ok"] or not http["delivery_ok"]:
        visible = "restart_listener" if not http["delivery_ok"] else "restore_gateway_route"
        actions = http_actions
    elif kube is not None and not kube["ok"]:
        visible = K8S_VISIBLE.get(kube["category"])
        actions = segment("kubernetes")
    else:
        visible, actions = None, ()
    observations = {row["probe"]: row for row in evidence[1:] if row["data"] is not None}
    possible = [set(group) for count in (1, 2) for group in combinations(actions, count) if not visible or visible in group]
    for action, row in observations.items():
        active = row["data"]["observed"] != row["data"]["baseline"]
        possible = [group for group in possible if (action in group) == active]
    attempted = {row["probe"] for row in evidence[1:]}
    hypotheses = []
    probes = []
    for action in actions:
        included = sum(action in group for group in possible)
        row = observations.get(action)
        hypotheses.append({
            "action": action, "label": CATALOGUE[action][0],
            "status": "confirmed" if row and included else
                      "eliminated" if not included else "plausible",
            "support": ([row["id"]] if row and included else []) + ([evidence[0]["id"]] if action == visible else []),
            "contradicts": [row["id"]] if row and not included else [],
            "missing": [] if row or not included else [action],
        })
        if action not in attempted and included:
            label, _, _, cost = CATALOGUE[action]
            probes.append(dict(id=action, label=label, cost=cost, split=min(included, len(possible) - included),
                               binding=int(included == len(possible)), permission="read-only",
                               observation=f"Current and approved baseline for {TARGETS[action]}",
                               freshness_seconds=FRESH_SECONDS))
    probes.sort(key=lambda row: (-row["split"] / row["cost"], -row["binding"], row["cost"], row["id"]))
    confirmed = set.intersection(*possible) if possible else set()
    proposal = [action for action in order() if action in confirmed]
    safe = (len(possible) == 1 and bool(confirmed) and all(action in observations for action in confirmed)
            and sql["control_ok"] and sql["primary_sentinel_ok"] and http["control_ok"])
    return {"hypotheses": hypotheses, "probes": probes, "count": len(possible),
            "possible": [sorted(group) for group in possible], "safe": safe, "forecast": proposal,
            "verdict": "Repair supported" if safe else "Collect evidence" if probes else "Abstain"}


def make_step(action, evidence, all_actions):
    observation = next((row for row in reversed(evidence) if row["probe"] == action and row["data"]), None)
    binding = observation["data"] if observation else {}
    return {"id": action, "action": action, "target": TARGETS[action],
            "expected": binding.get("observed"), "desired": binding.get("baseline"),
            "rollback": binding.get("observed"), "evidence": [observation["id"]] if observation else [],
            "depends_on": [other for other in DEPENDENCIES.get(action, ()) if other in all_actions]}


def candidate(evidence):
    investigation = diagnostic(evidence)
    actions = investigation["forecast"] if investigation["safe"] else []
    return {"steps": [make_step(action, evidence, actions) for action in actions]}


def reference(evidence):
    investigation = diagnostic(evidence)
    active = {row["probe"] for row in evidence[1:] if row["data"] and row["data"]["observed"] != row["data"]["baseline"]}
    needed = [name for name in order() if name in active] if investigation["safe"] else []
    return {"steps": [make_step(action, evidence, needed) for action in needed]}


def compile_plan(plan, evidence, current, baseline, generation, now=None):
    now = time.time() if now is None else now
    errors = []
    edges = []
    transformation = []
    corrected = None
    steps = {}
    keys = {"id", "action", "target", "expected", "desired", "rollback", "evidence", "depends_on"}

    def fail(code, message, action=None):
        errors.append({"code": code, "message": message, "step": action})

    action_list = plan.get("steps") if isinstance(plan, dict) and set(plan) == {"steps"} else None
    if not isinstance(action_list, list) or len(action_list) > 6:
        fail("SCHEMA", "A proposal must contain one steps array with at most six actions.")
        action_list = []
    elif not action_list:
        fail("ABSTAIN", "No evidence-supported actions were proposed.")
    index = {row["id"]: row for row in evidence}
    functional = evidence[0] if evidence else None
    if action_list and (not functional or now - functional["at"] > FRESH_SECONDS or functional["generation"] != generation):
        fail("STALE_BASELINE", "Refresh the observed incident state before compiling.")
    if action_list and functional:
        observed = functional["data"]
        if not (observed["sqlite"]["control_ok"] and observed["sqlite"]["primary_sentinel_ok"] and observed["http"]["control_ok"]):
            fail("POLICY", "The declared independent controls and primary sentinel must pass before repair.")
        if all(row["ok"] for row in observed["services"].values()):
            fail("POLICY", "Functional evidence shows a healthy workload. Abstain from repair.")

    seen_actions = {}
    for item in action_list:
        if (not isinstance(item, dict) or set(item) != keys
                or any(not isinstance(item[key], str) or not 0 < len(item[key]) <= 80 for key in ("id", "action", "target"))
                or any(not isinstance(item[key], list) or len(item[key]) > 6
                       or any(not isinstance(value, str) or len(value) > 80 for value in item[key])
                       for key in ("evidence", "depends_on"))):
            fail("SCHEMA", "Actions need an ID, capability, target, integer transitions, evidence IDs and dependencies.")
            continue
        sid, action = item["id"], item["action"]
        if action not in TARGETS:
            fail("CAPABILITY", "The capability is outside the closed local catalogue.", sid)
            continue
        if sid in steps or action in seen_actions:
            previous = next((entry for entry in action_list if isinstance(entry, dict) and
                             entry.get("id") == seen_actions.get(action)), {})
            conflicts = any(previous.get(key) != item[key] for key in ("target", "expected", "desired", "rollback"))
            fail("CONFLICT" if conflicts else "DUPLICATE", "Each owned resource permits one consistent transition.", sid)
            continue
        steps[sid] = Step(sid, action, item["target"], item["expected"], item["desired"], item["rollback"],
                          tuple(item["evidence"]), tuple(item["depends_on"]))
        seen_actions[action] = sid
        if item["target"] != TARGETS[action]:
            fail("TARGET", f"Expected owned resource {TARGETS[action]}.", sid)
        if type(item["expected"]) is not int or type(item["desired"]) is not int:
            fail("PARAMETER", "Expected and desired values must be bound as integers.", sid)
        elif (item["expected"], item["desired"]) != (current[action], baseline[action]):
            fail("TRANSITION", "The transition differs from current state or the approved baseline.", sid)
        if current[action] == baseline[action]:
            fail("UNNECESSARY", "This resource is already at its approved baseline.", sid)
        if type(item["rollback"]) is not int or item["rollback"] != current[action]:
            fail("ROLLBACK", "The rollback value must match the observed prior state.", sid)
        citations = [index.get(ref) for ref in item["evidence"]]
        if not citations or any(row is None for row in citations):
            fail("MISSING_EVIDENCE", "Cite an observation from this incident.", sid)
        elif any(now - row["at"] > FRESH_SECONDS or row["generation"] != generation for row in citations):
            fail("STALE_EVIDENCE", "An evidence reference expired or predates a state change.", sid)
        elif not any(row["probe"] == action and row["data"] and row["data"]["target"] == item["target"]
                     and (row["data"]["observed"], row["data"]["baseline"]) == (item["expected"], item["desired"])
                     for row in citations):
            fail("UNGROUNDED", "No cited probe binds this resource and these transition values.", sid)

    graph = {}
    for sid, step in steps.items():
        required = set(step.depends_on)
        for predecessor in DEPENDENCIES.get(step.action, ()):
            if current[predecessor] != baseline[predecessor]:
                if predecessor in seen_actions:
                    required.add(seen_actions[predecessor])
                else:
                    fail("PRECONDITION", f"{predecessor} must precede {step.action}.", sid)
        missing = required - steps.keys()
        if missing:
            fail("DEPENDENCY", f"Unknown dependencies: {', '.join(sorted(missing))}.", sid)
        graph[sid] = sorted(required & steps.keys())
        edges.extend((parent, sid) for parent in graph[sid])

    try:
        order = list(TopologicalSorter(graph).static_order())
        # Preserve independent source order where possible. A graph may have several valid schedules.
        positions = {sid: pos for pos, sid in enumerate(steps)}
        reversed_edges = [(a, b) for a, b in edges if positions[a] >= positions[b]]
        if reversed_edges:
            if not errors:
                original = {item["id"]: item for item in action_list}
                corrected = {"steps": [original[sid] for sid in order]}
            for first, second in reversed_edges:
                fail("ORDER", f"{first} must run before {second}.", second)
    except CycleError:
        fail("CYCLE", "The declared action dependencies contain a cycle.")
    compiled = None
    if not errors:
        compiled = {"scope": SCOPE, "policy": POLICY, "capabilities": CAPABILITIES, "verification": VERIFY,
                    "steps": [item | {"depends_on": graph[item["id"]]} for item in action_list]}
        if compiled["steps"] != action_list:
            transformation.append({"kind": "resolve dependencies", "before": action_list, "after": compiled["steps"]})
    if corrected:
        transformation.append({"kind": "suggested reorder", "before": action_list, "after": corrected["steps"]})
    return {"ok": compiled is not None, "diagnostics": errors, "edges": edges, "original": plan, "compiled": compiled,
            "suggestion": corrected, "transformations": transformation, "original_hash": digest(plan),
            "compiled_hash": digest(compiled) if compiled else None,
            "checks": ["schema", "capabilities", "fresh evidence", "resource scope", "parameter binding",
                       "transitions", "dependencies", "cycles", "order", "conflicts", "necessity", "policy", "rollback", "oracle"]}

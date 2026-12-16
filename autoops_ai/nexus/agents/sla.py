"""SLA agent: decides how urgent an incident is.

Pure logic with no Nexus imports, so it can be tested on its own. The coordinator gives it
the failing service ids, whether the fault is compound, and how long the incident has been open.

The SLA agent never skips human approval. It sets urgency, the deadline, how long an approval
stays valid, and when to escalate.
"""
import time

# Business importance of each service. Nexus lab ids first, Kubernetes ids later.
CRITICALITY = {
    "sqlite": "critical",        # Orders Database
    "gateway": "high",           # API Gateway
    "delivery": "high",          # Order Service
    "http_control": "low",       # independent controls
    "db_control": "low",
    "monitor": "low",
    "k8s-orders": "critical",    # Kubernetes orders deployment (Phase 5)
}
BASE_PRIORITY = {"critical": 1, "high": 2, "medium": 3, "low": 4}
DEADLINE_SECONDS = {0: 5 * 60, 1: 15 * 60, 2: 60 * 60, 3: 4 * 60 * 60, 4: None}
# Urgent incidents get a shorter approval window, so an approval can't sit around while the system changes.
APPROVAL_SECONDS = {0: 60, 1: 120, 2: 180, 3: 180, 4: 180}


def assess(failing, compound=False, opened_at=None, now=None):
    """Return the SLA decision for one incident.

    failing: iterable of service ids whose functional check failed
    compound: True when the fault has more than one cause
    opened_at, now: epoch seconds; used to escalate long-running incidents
    """
    now = time.time() if now is None else now
    failing = sorted(set(failing))
    age = max(0.0, now - opened_at) if opened_at is not None else 0.0
    reasons = []

    if not failing:
        level = 4
        reasons.append("No functional check is failing (stale or false alert).")
    else:
        ranked = sorted(failing, key=lambda service: BASE_PRIORITY[CRITICALITY.get(service, "medium")])
        worst = ranked[0]
        level = BASE_PRIORITY[CRITICALITY.get(worst, "medium")]
        reasons.append(f"{worst} is {CRITICALITY.get(worst, 'medium')} (P{level}).")
        if compound and level > 0:
            level -= 1
            reasons.append(f"Compound fault: raised to P{level}.")
    # The deadline is fixed when the incident is classified. Ageing raises attention
    # (priority and approval window) but does not move the deadline.
    deadline = DEADLINE_SECONDS[level]
    if failing and deadline and age > deadline / 2 and level > 0:
        level -= 1
        reasons.append(f"Open for {int(age)}s, past half its deadline: raised to P{level}.")

    overdue = bool(deadline and age > deadline)
    if overdue:
        reasons.append("Deadline passed: escalate to the on-call engineer.")
    return {
        "priority": f"P{level}",
        "level": level,
        "affected": failing,
        "deadline_seconds": deadline,
        "deadline_at": (opened_at + deadline) if (deadline and opened_at is not None) else None,
        "approval_seconds": APPROVAL_SECONDS[level],
        "age_seconds": round(age, 1),
        "overdue": overdue,
        "escalate": overdue,
        "reason": " ".join(reasons),
    }


def failing_services(sample):
    """Service ids whose check failed, from a Twin.sample() result."""
    return [service for service, health in (sample or {}).get("services", {}).items() if not health.get("ok")]

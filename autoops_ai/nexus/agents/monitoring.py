"""Monitoring agent: watches real functional checks and opens an incident."""
from .base import Agent, functional_failures


class MonitoringAgent(Agent):
    name = "monitoring"
    title = "Monitoring agent"
    role = "Runs real health checks (database write/read, HTTP responses) and opens an incident when one fails."

    def run(self, payload):
        incident = self.rt.incident
        active = incident and incident["status"] not in ("reset", "recovered")
        if payload.get("scenario") and not active:
            # In the lab a fault is injected on purpose; the checks that follow are real.
            self.rt.do_start({key: payload[key] for key in ("scenario", "target", "compound") if key in payload})
        incident = self.rt.active()
        failing = functional_failures(incident)
        if failing:
            self.decide(f"Functional checks failing on {', '.join(failing)}. Opening an investigation.", failing=failing)
            self.tell("rca", "Find the root cause of the failing checks.", failing=failing)
        else:
            self.decide("Live checks pass despite the alert. Asking RCA to confirm before any change.", failing=[])
            self.tell("rca", "The alert is not confirmed by live checks. Confirm or abstain.", failing=[])
        return failing

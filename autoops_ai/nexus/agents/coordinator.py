"""Coordinator: runs the agents in order and enforces the hand-off rules.

Monitoring -> RCA -> SLA -> Planning <-> Verifier -> human approval -> Execution -> Feedback.
The coordinator stops at human approval. The operator approves and executes through the
existing commands, and Execution and Feedback report afterwards.
"""
from .base import require
from .execution import ExecutionAgent
from .feedback import FeedbackAgent
from .monitoring import MonitoringAgent
from .planning import ROUTING, PlanningAgent
from .rca import RCAAgent
from .sla import SLAAgent
from .verifier import VerifierAgent

# Which agent owns each pipeline stage, for the Agent Observatory.
STAGE_OWNERS = {
    "monitor": "monitoring", "detect": "monitoring", "probe": "rca", "diagnose": "rca", "sla": "sla",
    "plan": "planning", "compile": "verifier", "policy": "verifier", "sandbox": "verifier",
    "approve": "human", "execute": "execution", "verify": "execution", "memory": "feedback",
}


class Coordinator:
    def __init__(self, runtime):
        self.rt = runtime
        self.monitoring = MonitoringAgent(runtime)
        self.rca = RCAAgent(runtime)
        self.sla = SLAAgent(runtime)
        self.planning = PlanningAgent(runtime)
        self.verifier = VerifierAgent(runtime)
        self.execution = ExecutionAgent(runtime)
        self.feedback = FeedbackAgent(runtime)
        self.order = [self.monitoring, self.rca, self.sla, self.planning, self.verifier, self.execution, self.feedback]

    def describe(self):
        agents = [agent.describe() | {"stages": [key for key, owner in STAGE_OWNERS.items() if owner == agent.name]}
                  for agent in self.order]
        return agents + [{"id": "human", "title": "Human operator", "role": "Approves one sandbox-verified plan, once.",
                          "stages": ["approve"]}]

    def run(self, payload):
        routing = payload.get("routing", "rules_first")
        require(routing in ROUTING, "Choose rules_first or compare_all routing.")
        require(not self.rt.stop.is_set(), "The execution gate is stopped. Restore the baseline to resume.")
        self.monitoring.run(payload)
        incident = self.rt.active()
        self.rt.event("autopilot_started", f"Agents started with {routing} routing", routing=routing)
        if self.rca.run():
            self.sla.run()
            if not self.rt.stop.is_set():
                candidates = self.planning.run(routing, self.verifier)
                if not self.rt.stop.is_set():
                    self.verifier.run(candidates)
        else:
            self.sla.run()
        return self.summary(incident)

    def after_execution(self, compiled, outcome):
        self.execution.report(outcome)
        self.feedback.learn(compiled, outcome)

    @staticmethod
    def summary(incident):
        sla = incident.get("sla") or {}
        return {"incident": incident["id"], "status": incident["status"], "priority": sla.get("priority"),
                "recommendation": incident["recommendation"],
                "branches": [{"id": row["id"], "status": row["status"]} for row in incident["branches"]]}

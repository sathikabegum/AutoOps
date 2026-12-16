"""Shared pieces for every Nexus agent.

An agent here has one job, reads the shared incident record, decides its next action, acts,
and can hand work to another agent. Agents talk by writing events into the hash-linked journal,
so every message and decision can be replayed later.
"""


class Agent:
    name = "agent"
    title = "Agent"
    role = ""

    def __init__(self, runtime):
        self.rt = runtime

    def tell(self, to, summary, **data):
        """Send a message to another agent (or to the human) through the journal."""
        self.rt.event("agent_message", summary, sender=self.name, to=to, **data)

    def decide(self, summary, **data):
        """Record a decision this agent made and why."""
        self.rt.event("agent_decision", summary, agent=self.name, **data)

    def describe(self):
        return {"id": self.name, "title": self.title, "role": self.role}


def require(condition, message):
    # Imported late: runtime imports the agents package.
    from ..runtime import require as runtime_require
    runtime_require(condition, message)


def functional_failures(incident):
    """Service ids failing in the most recent functional check of this incident."""
    row = next((row for row in reversed(incident["evidence"]) if row["probe"] == "functional"), None)
    services = (row["data"] or {}).get("services", {}) if row else {}
    return sorted(service for service, health in services.items() if not health.get("ok"))

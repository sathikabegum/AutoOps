"""Feedback agent: keeps a trust score for each repair profile and tells Planning."""
from .base import Agent
from .planning import profile


class FeedbackAgent(Agent):
    name = "feedback"
    title = "Feedback agent"
    role = "Updates trust for each repair profile after live execution; verified fixes are stored in memory."

    def learn(self, compiled, outcome):
        key = profile(compiled)
        if not key:
            return None
        trust = self.rt.journal.record_trust(key, outcome["passed"])
        label = key.replace(",", ", ")
        self.rt.event("trust_updated", f"Trust for {label}: {trust['successes']}/{trust['uses']}", trust=trust)
        self.tell("planning", f"{label} has worked {trust['successes']} of {trust['uses']} time(s).", trust=trust)
        return trust

"""Execution agent: runs the one approved plan for real, checks after each step, undoes on failure.

The live repair itself is Runtime.do_execute and repair(); this agent reports the result to the
other agents. A failed live repair is never retried automatically: Nexus requires a human and a
baseline restore after a live failure.
"""
from .base import Agent


class ExecutionAgent(Agent):
    name = "execution"
    title = "Execution agent"
    role = "Runs the approved plan on the live system, verifies twice, and rolls back on any failure."

    def report(self, outcome):
        if outcome["passed"]:
            self.tell("feedback", "Live repair passed functional verification twice. Record it.",
                      mutations=len(outcome["mutations"]))
        else:
            self.tell("human", f"Live repair failed ({outcome['error']}); rollback {outcome['rollback']}. "
                               "Human action needed before any retry.", rollback=outcome["rollback"])

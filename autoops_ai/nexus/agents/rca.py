"""RCA agent: chooses which read-only probe to run next until one cause is left, or abstains."""
import time

from .base import Agent


class RCAAgent(Agent):
    name = "rca"
    title = "Root-cause analysis agent"
    role = "Picks the most informative read-only probe, runs it, rules out causes, and abstains if unsure."

    def run(self, time_budget=2.0):
        from ..runtime import MAX_PROBES
        incident = self.rt.active()
        deadline = time.monotonic() + time_budget
        while True:
            diagnosis = incident["diagnosis"]
            if diagnosis["safe"]:
                causes = diagnosis["forecast"]
                self.decide(f"Evidence supports one cause: {', '.join(causes)}.", forecast=causes,
                            remaining=diagnosis["count"])
                self.tell("planning", "Plan a repair for the confirmed cause.", forecast=causes)
                return True
            if (not diagnosis["probes"] or incident["probes"] >= MAX_PROBES
                    or time.monotonic() >= deadline or self.rt.stop.is_set()):
                break
            choice = diagnosis["probes"][0]
            why = (f"it separates {choice['split']} of the {diagnosis['count']} remaining hypotheses"
                   if choice["split"] else "a repair needs this binding evidence before it can be planned")
            self.decide(f"Next probe: {choice['label']} (cost {choice['cost']}), because {why}.", probe=choice["id"])
            self.rt.do_probe({"probe": choice["id"]})
        incident["status"] = "abstained"
        self.rt.event("abstained", "The evidence does not support a single safe repair")
        self.tell("human", "Evidence does not support a safe repair. No change was made; please investigate.",
                  remaining=incident["diagnosis"]["count"], forecast=incident["diagnosis"]["forecast"])
        return False

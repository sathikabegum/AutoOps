"""Verifier agent: OpsForge checks plus sandbox runs on equivalent copies of the broken system."""
from .base import Agent


class VerifierAgent(Agent):
    name = "verifier"
    title = "Verifier agent"
    role = "Checks every plan with OpsForge, tests admissible plans in isolated sandbox copies, and sends rejections back."

    def check(self, plan, record=False):
        return self.rt.do_compile({"plan": plan}) if record else self.rt.validate(plan)

    def run(self, candidates):
        incident, _evidence, scenario, observed, started = self.rt.begin_sandbox()
        specs = list(candidates) + [("observe", "Observation", None, {"provider": "No intervention", "tokens": 0})]
        self.rt.run_sandbox(incident, specs, scenario, observed, started)
        key = incident["recommendation"]
        if key:
            branch = next(row for row in incident["branches"] if row["id"] == key)
            sla = incident.get("sla") or {}
            self.tell("human", f"{branch['title']} recovered the sandbox copy. Approve it to run on the live system.",
                      branch=key, priority=sla.get("priority"))
        else:
            self.tell("human", "No candidate recovered the sandbox copy. Nothing will run; please investigate.")
        return key

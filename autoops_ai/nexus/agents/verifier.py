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
        checked = [row for row in incident["branches"] if row["compilation"]]
        accepted = sum(row["compilation"]["ok"] for row in checked)
        self.rt.stage("compile", "done" if accepted else "blocked",
                      f"OpsForge accepted {accepted} of {len(checked)} candidate plan(s).", agent=self.name,
                      tools=["OpsForge", "TopologicalSorter"])
        self.rt.stage("policy", "done" if accepted else "blocked", "local-repair/1", agent=self.name)
        key = incident["recommendation"]
        if key:
            branch = next(row for row in incident["branches"] if row["id"] == key)
            sla = incident.get("sla") or {}
            self.tell("human", f"{branch['title']} recovered the sandbox copy. Approve it to run on the live system.",
                      branch=key, priority=sla.get("priority"))
        else:
            self.tell("human", "No candidate recovered the sandbox copy. Nothing will run; please investigate.")
        return key

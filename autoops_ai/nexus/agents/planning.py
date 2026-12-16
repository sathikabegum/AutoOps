"""Planning agent: memory, then template, then the LLM, then the evidence planner.

"rules_first" routing calls the LLM only when no rule-based plan is admissible. This is the
routing idea the paper lists as untested future work. "compare_all" sends every planner to the
sandbox, as the original Nexus comparison does.
"""
import time

from ..opsforge import candidate, reference
from .base import Agent

ROUTING = ("rules_first", "compare_all")
MAX_MODEL_ATTEMPTS = 3        # first proposal plus two corrections after Verifier feedback


def profile(plan):
    return ",".join(sorted(step["action"] for step in (plan or {}).get("steps", [])))


class PlanningAgent(Agent):
    name = "planning"
    title = "Planning agent"
    role = "Chooses where a fix comes from (memory, template, LLM, evidence planner) and retries the LLM with Verifier feedback."

    def run(self, routing, verifier):
        incident = self.rt.active()
        evidence = incident["evidence"]
        candidates = []
        admissible = False
        began = time.monotonic()

        lookup = self.rt.do_retrieve({})
        if lookup["plan"]:
            trust = self.rt.journal.trust(profile(lookup["plan"]))
            if trust["uses"] >= 2 and trust["score"] < 0.5:
                self.decide(f"Memory fix from {lookup['source']} has failed more often than it worked "
                            f"({trust['successes']}/{trust['uses']}); not reusing it.", trust=trust)
            else:
                candidates.append(("memory", "Verified memory", lookup["plan"],
                                   {"provider": f"Memory ({lookup['source']})", "tokens": 0, "trust": trust}))
                admissible = True
                self.decide(f"Reusing the verified fix from {lookup['source']}, rebound to fresh evidence.", trust=trust)
        else:
            self.decide("No compatible verified fix in memory.")

        template = reference(evidence)
        if template["steps"]:
            check = verifier.check(template)
            candidates.append(("reference", "Deterministic reference", template,
                               {"provider": "Allowlisted runbook", "tokens": 0}))
            admissible = admissible or check["ok"]
            self.decide("The runbook template matches this cause." if check["ok"]
                        else "The runbook template was rejected by OpsForge.", ok=check["ok"])
        else:
            self.decide("No runbook template matches this cause.")

        if routing == "compare_all" or not admissible:
            if self.rt.mode == "local":
                plan, meta = self.ask_model(evidence, verifier)
                candidates.append(("direct", "Direct model", plan, meta))
            else:
                self.decide("No LLM is connected (offline mode); continuing with rule-based planners.")
        else:
            self.decide("A rule-based plan is admissible, so the LLM was not called (rules first).")

        if routing == "compare_all" or not admissible:
            candidates.append(("grounded", "Evidence-grounded", candidate(evidence),
                               {"provider": "Observable-evidence planner", "tokens": 0}))
        sources = ", ".join(row[1] for row in candidates) or "none"
        self.rt.stage("plan", "done" if candidates else "blocked", f"{len(candidates)} candidate plan(s): {sources}.",
                      began, agent=self.name, provider=", ".join(row[3].get("provider") or row[1] for row in candidates),
                      tools=["Recovery memory", "Allowlisted runbook"] + (["LLM runner"] if any(row[0] == "direct" for row in candidates) else []),
                      inputs=[row["id"] for row in evidence])
        self.tell("verifier", f"Test {len(candidates)} candidate plan(s) in the sandbox.",
                  candidates=[row[0] for row in candidates], routing=routing)
        return candidates

    def ask_model(self, evidence, verifier):
        feedback = None
        attempts = []
        plan, meta = None, {}
        for attempt in range(1, MAX_MODEL_ATTEMPTS + 1):
            plan, meta = self.rt.model_plan(evidence, feedback=feedback)
            self.rt.record_model(plan, meta, evidence)
            if plan is None:
                attempts.append({"attempt": attempt, "ok": False, "error": meta.get("error")})
                break
            check = verifier.check(plan, record=True)
            codes = sorted({row["code"] for row in check["diagnostics"]})
            attempts.append({"attempt": attempt, "ok": check["ok"], "codes": codes})
            if check["ok"]:
                break
            if attempt < MAX_MODEL_ATTEMPTS:
                verifier.tell("planning", f"Model plan rejected ({', '.join(codes)}). Send a corrected plan.",
                              codes=codes, attempt=attempt)
                feedback = {"rejected_plan": plan,
                            "diagnostics": [{"code": row["code"], "message": row["message"]} for row in check["diagnostics"]]}
        return plan, dict(meta, attempts=attempts)

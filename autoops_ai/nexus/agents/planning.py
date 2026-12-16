"""Planning agent: memory, then template, then the LLM, then the evidence planner.

"rules_first" routing calls the LLM only when no rule-based plan is admissible. This is the
routing idea the paper lists as untested future work. "compare_all" sends every planner to the
sandbox, as the original Nexus comparison does.

Evidence binding: the LLM chooses which capabilities to use and in what order. The agent then
fills each step's target, current value, target value, rollback value and evidence citation
from the observed evidence. The raw LLM plan is kept as its own branch, so the sandbox compares
the same model answer with and without binding at no extra inference cost.
"""
import time

from ..opsforge import candidate, make_step, reference
from ..workload import TARGETS
from .base import Agent

ROUTING = ("rules_first", "compare_all")
MAX_MODEL_ATTEMPTS = 3        # first proposal plus two corrections after Verifier feedback


def profile(plan):
    return ",".join(sorted(step["action"] for step in (plan or {}).get("steps", [])))


def problems(check, plan):
    """Compiler diagnostics with the step's capability named, so the model knows what to change."""
    steps = plan.get("steps") if isinstance(plan, dict) and isinstance(plan.get("steps"), list) else []
    actions = {step.get("id"): step.get("action") for step in steps if isinstance(step, dict)}
    return [{"step": row["step"], "action": actions.get(row["step"]), "code": row["code"], "message": row["message"]}
            for row in check["diagnostics"]]


def bind(plan, evidence):
    """Keep the model's choice and order of capabilities; take every value from observed evidence."""
    if not isinstance(plan, dict) or not isinstance(plan.get("steps"), list):
        return None
    actions = []
    for step in plan["steps"]:
        action = step.get("action") if isinstance(step, dict) else None
        if isinstance(action, str) and action in TARGETS and action not in actions:
            actions.append(action)
    return {"steps": [make_step(action, evidence, actions) for action in actions]}


class PlanningAgent(Agent):
    name = "planning"
    title = "Planning agent"
    role = "Chooses where a fix comes from (memory, template, LLM, evidence planner), binds LLM plans to observed values, and retries with Verifier feedback."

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
                plan, bound, meta = self.ask_model(evidence, verifier)
                candidates.append(("direct", "Direct model", plan, meta))
                if bound is not None:
                    candidates.append(("bound", "Model + evidence binding", bound,
                                       {"provider": f"{meta.get('provider') or 'Model'} + evidence binding",
                                        "model_derived": True, "tokens": 0,
                                        "total_tokens": meta.get("total_tokens"), "attempts": meta.get("attempts")}))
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
        """Ask the LLM, check its raw plan and its evidence-bound version, retry with feedback.

        Stops as soon as either version is admissible, so no inference is spent once a usable
        plan exists. Returns (raw plan, bound plan, metadata with every attempt).
        """
        feedback = None
        attempts = []
        plan, bound, meta = None, None, {}
        for attempt in range(1, MAX_MODEL_ATTEMPTS + 1):
            answer, answer_meta = self.rt.model_plan(evidence, feedback=feedback)
            self.rt.record_model(answer, answer_meta, evidence)
            if answer is None:
                attempts.append({"attempt": attempt, "ok": False, "bound_ok": False, "error": answer_meta.get("error")})
                if plan is None:
                    meta = answer_meta          # nothing usable yet: show this error on the branch
                else:
                    self.decide(f"Retry {attempt} failed ({answer_meta.get('error')}); keeping the previous model plan.")
                break
            plan, meta = answer, answer_meta
            check = verifier.check(plan, record=True)
            bound = bind(plan, evidence)
            bound_check = verifier.check(bound, record=True) if bound and bound["steps"] else None
            codes = sorted({row["code"] for row in check["diagnostics"]})
            bound_codes = sorted({row["code"] for row in bound_check["diagnostics"]}) if bound_check else ["ABSTAIN"]
            bound_ok = bool(bound_check and bound_check["ok"])
            attempts.append({"attempt": attempt, "ok": check["ok"], "codes": codes,
                             "bound_ok": bound_ok, "bound_codes": bound_codes})
            if check["ok"] or bound_ok:
                if not check["ok"]:
                    self.decide(f"The model chose usable repairs but its values were invalid ({', '.join(codes)}). "
                                "Evidence binding filled the values and the bound plan is admissible.",
                                codes=codes, attempt=attempt)
                break
            if attempt < MAX_MODEL_ATTEMPTS:
                found = problems(check, plan) + (problems(bound_check, bound) if bound_check else [])
                unique = list({(row["action"], row["code"]): row for row in found}.values())
                listed = "; ".join(f"{row['action'] or row['step'] or 'plan'}: {row['code']}" for row in unique)
                verifier.tell("planning", f"Model plan rejected. Problems: {listed}. Send a corrected plan.",
                              problems=unique, attempt=attempt)
                feedback = {"rejected_plan": plan, "problems": unique}
        return plan, bound, dict(meta, attempts=attempts)

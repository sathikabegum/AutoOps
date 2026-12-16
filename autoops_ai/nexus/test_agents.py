"""Checks for the agent layer: SLA rules, the autopilot hand-offs, LLM retries, trust and escalation."""
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from .agents import sla
from .runtime import LabError, Runtime
from .server import handler

FAKE_RUNNER = """#!{python}
# Test stand-in for the Groq runner. It builds a plan from the probe evidence it receives.
# mode "order": wrong order until it gets verifier feedback, then the right order.
# mode "values": right actions and order, but always a no-op transition (desired = current value).
# mode "extra": also proposes repairs that are not needed, until feedback names them as UNNECESSARY
# (the failure seen with the real model).
# mode "extra_then_error": like "extra", but the retry fails the way Groq did (no JSON produced).
import json, sys
for line in sys.stdin:
    request = json.loads(line)
    payload = json.loads(request["evidence"])
    with open({log!r}, "a") as log:
        log.write(json.dumps({{"feedback": "previous_attempt" in payload}}) + "\\n")
    if {mode!r} == "extra_then_error" and "previous_attempt" in payload:
        print(json.dumps({{"content": None, "promptTokens": None, "instructionTokens": None, "returnedTokens": None,
                          "generationMs": None, "error": "Groq HTTP 400: json_validate_failed", "provider": "Fake LLM"}}))
        continue
    steps = []
    named = {{item["action"] for item in payload.get("previous_attempt", {{}}).get("problems", [])
             if item["code"] == "UNNECESSARY"}}
    for row in payload["evidence"]:
        data = row["data"]
        if row["probe"] not in payload["catalogue"] or not data:
            continue
        needed = data["observed"] != data["baseline"]
        extra = {mode!r}.startswith("extra") and row["probe"] not in named
        if needed or extra:
            desired = data["observed"] if {mode!r} == "values" else data["baseline"]
            steps.append({{"id": row["probe"], "action": row["probe"], "target": data["target"],
                          "expected": data["observed"], "desired": desired, "rollback": data["observed"],
                          "evidence": [row["id"]], "depends_on": []}})
    steps.sort(key=lambda step: step["action"], reverse={mode!r} == "order" and "previous_attempt" not in payload)
    print(json.dumps({{"content": json.dumps({{"steps": steps}}), "promptTokens": 10, "instructionTokens": 0,
                      "returnedTokens": 5, "generationMs": 1.0, "error": None, "provider": "Fake LLM"}}))
"""


class SLARules(unittest.TestCase):
    T = 1_000_000.0

    def test_priorities(self):
        self.assertEqual(sla.assess(["sqlite"], opened_at=self.T, now=self.T)["priority"], "P1")
        self.assertEqual(sla.assess(["sqlite", "gateway"], compound=True, opened_at=self.T, now=self.T)["priority"], "P0")
        self.assertEqual(sla.assess(["gateway", "delivery"], opened_at=self.T, now=self.T)["priority"], "P2")
        self.assertEqual(sla.assess(["http_control"], opened_at=self.T, now=self.T)["priority"], "P4")
        self.assertEqual(sla.assess(["unknown"], opened_at=self.T, now=self.T)["priority"], "P3")
        stale = sla.assess([], opened_at=self.T, now=self.T)
        self.assertEqual((stale["priority"], stale["deadline_seconds"]), ("P4", None))

    def test_ageing_keeps_the_original_deadline(self):
        early = sla.assess(["sqlite"], opened_at=self.T, now=self.T + 400)
        self.assertEqual(early["priority"], "P1")
        aged = sla.assess(["sqlite"], opened_at=self.T, now=self.T + 500)
        self.assertEqual((aged["priority"], aged["deadline_seconds"], aged["overdue"]), ("P0", 900, False))
        late = sla.assess(["sqlite"], opened_at=self.T, now=self.T + 901)
        self.assertTrue(late["overdue"] and late["escalate"])

    def test_failing_services(self):
        sample = {"services": {"sqlite": {"ok": False}, "gateway": {"ok": True}}}
        self.assertEqual(sla.failing_services(sample), ["sqlite"])
        self.assertEqual(sla.failing_services(None), [])


class AgentFlow(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.log = Path(self.temp.name) / "model_calls.jsonl"
        self.runtime = self.make_runtime()

    def make_runtime(self, runner=None):
        runtime = Runtime(Path(self.temp.name) / f"events-{time.monotonic_ns()}.sqlite3",
                          model_runner=runner, telemetry_interval=60)
        self.addCleanup(runtime.close)
        return runtime

    def fake_runner(self, mode="order"):
        path = Path(self.temp.name) / f"fake_runner_{mode}.py"
        path.write_text(FAKE_RUNNER.format(python=sys.executable, log=str(self.log), mode=mode))
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
        return str(path)

    def model_calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def command(self, name, runtime=None, **payload):
        return (runtime or self.runtime).command(name, payload)

    def incident(self, runtime=None):
        return json.loads((runtime or self.runtime).view)["incident"]

    def events(self, kind, runtime=None):
        return [row for row in self.incident(runtime)["events"] if row["kind"] == kind]

    def messages(self, sender, to, runtime=None):
        return [row["detail"] for row in self.events("agent_message", runtime)
                if row["detail"]["sender"] == sender and row["detail"]["to"] == to]

    def approve_and_execute(self, runtime=None):
        incident = self.incident(runtime)
        branch = next(row for row in incident["branches"] if row["id"] == incident["recommendation"])
        approval = self.command("review", runtime, branch=branch["id"], decision="approve",
                                hash=branch["compilation"]["compiled_hash"], fingerprint=branch["fingerprint"])
        return self.command("execute", runtime, approval=approval["id"])

    def test_autopilot_priorities_and_recommendations(self):
        expected = {"guard": ("P1", True), "lock_guard": ("P0", True), "route": ("P2", True),
                    "listener_route": ("P1", True), "ambiguous": ("P1", False), "stale_alert": ("P4", False)}
        for fault, (priority, repairable) in expected.items():
            with self.subTest(fault=fault):
                summary = self.command("autopilot", scenario=fault)
                self.assertEqual(summary["priority"], priority)
                if repairable:
                    self.assertEqual(summary["status"], "awaiting approval")
                    self.assertEqual(summary["recommendation"], "reference")
                    self.assertEqual({row["id"] for row in summary["branches"]}, {"reference", "observe"})
                    self.assertTrue(self.messages("verifier", "human"))
                else:
                    self.assertEqual(summary["status"], "abstained")
                    self.assertIsNone(summary["recommendation"])
                    self.assertTrue(self.messages("rca", "human"))
                self.assertTrue(self.messages("monitoring", "rca"))
                self.command("reset")

    def test_rules_first_does_not_call_the_model(self):
        runtime = self.make_runtime(self.fake_runner())
        summary = self.command("autopilot", runtime, scenario="lock_guard")
        self.assertEqual(summary["recommendation"], "reference")
        self.assertEqual(self.model_calls(), [])
        decisions = [row["detail"]["summary"] for row in self.events("agent_decision", runtime)]
        self.assertTrue(any("LLM was not called" in text for text in decisions))

    def test_compare_all_retries_the_model_with_verifier_feedback(self):
        runtime = self.make_runtime(self.fake_runner())
        summary = self.command("autopilot", runtime, scenario="lock_guard", routing="compare_all")
        self.assertEqual([call["feedback"] for call in self.model_calls()], [False, True])
        rejection = self.messages("verifier", "planning", runtime)
        self.assertEqual(len(rejection), 1)
        self.assertIn("ORDER", {row["code"] for row in rejection[0]["problems"]})
        branches = {row["id"]: row for row in self.incident(runtime)["branches"]}
        self.assertEqual(set(branches), {"reference", "direct", "bound", "grounded", "observe"})
        self.assertEqual(branches["direct"]["status"], "verified")
        self.assertEqual(branches["bound"]["status"], "verified")
        attempts = branches["direct"]["provenance"]["attempts"]
        self.assertEqual([(row["ok"], row["bound_ok"]) for row in attempts], [(False, False), (True, True)])
        self.assertIn("ORDER", attempts[0]["bound_codes"])
        self.assertEqual(branches["direct"]["provenance"]["provider"], "Fake LLM")
        self.assertIsNotNone(summary["recommendation"])

    def test_evidence_binding_rescues_invalid_model_values(self):
        runtime = self.make_runtime(self.fake_runner("values"))
        summary = self.command("autopilot", runtime, scenario="lock_guard", routing="compare_all")
        self.assertEqual(len(self.model_calls()), 1)          # bound plan was admissible, so no retries
        branches = {row["id"]: row for row in self.incident(runtime)["branches"]}
        self.assertEqual(branches["direct"]["status"], "rejected")
        self.assertIn("TRANSITION", {row["code"] for row in branches["direct"]["compilation"]["diagnostics"]})
        self.assertEqual(branches["bound"]["status"], "verified")
        self.assertTrue(branches["bound"]["provenance"]["model_derived"])
        self.assertEqual(branches["bound"]["provenance"]["total_tokens"], 15)
        self.assertEqual(summary["recommendation"], "reference")   # tie on mutations: no-inference rule wins
        decisions = [row["detail"]["summary"] for row in self.events("agent_decision", runtime)]
        self.assertTrue(any("Evidence binding filled the values" in text for text in decisions))

    def test_feedback_names_the_unnecessary_step(self):
        runtime = self.make_runtime(self.fake_runner("extra"))
        self.command("autopilot", runtime, scenario="lock_guard", routing="compare_all")
        self.assertEqual(len(self.model_calls()), 2)
        rejection = self.messages("verifier", "planning", runtime)
        self.assertEqual(len(rejection), 1)
        unnecessary = {row["action"] for row in rejection[0]["problems"] if row["code"] == "UNNECESSARY"}
        self.assertEqual(unnecessary, {"enable_writes"})
        self.assertIn("enable_writes: UNNECESSARY", rejection[0]["summary"])
        branches = {row["id"]: row for row in self.incident(runtime)["branches"]}
        attempts = branches["direct"]["provenance"]["attempts"]
        self.assertEqual([(row["ok"], row["bound_ok"]) for row in attempts], [(False, False), (True, True)])
        self.assertIn("UNNECESSARY", attempts[0]["bound_codes"])
        self.assertEqual((branches["direct"]["status"], branches["bound"]["status"]), ("verified", "verified"))

    def test_failed_retry_keeps_the_previous_model_plan(self):
        runtime = self.make_runtime(self.fake_runner("extra_then_error"))
        self.command("autopilot", runtime, scenario="lock_guard", routing="compare_all")
        self.assertEqual(len(self.model_calls()), 2)
        branches = {row["id"]: row for row in self.incident(runtime)["branches"]}
        self.assertEqual(branches["direct"]["status"], "rejected")      # shows the first plan, not "unavailable"
        self.assertEqual(branches["bound"]["status"], "rejected")
        attempts = branches["direct"]["provenance"]["attempts"]
        self.assertEqual(attempts[-1]["error"], "Groq HTTP 400: json_validate_failed")
        decisions = [row["detail"]["summary"] for row in self.events("agent_decision", runtime)]
        self.assertTrue(any("keeping the previous model plan" in text for text in decisions))
        self.assertEqual(self.incident(runtime)["recommendation"], "reference")

    def test_execution_feeds_trust_and_memory_reuse(self):
        self.command("autopilot", scenario="guard")
        receipt = self.approve_and_execute()
        self.assertTrue(receipt["outcome"]["passed"])
        self.assertTrue(self.messages("execution", "feedback"))
        trust = json.loads(self.runtime.view)["trust"]
        self.assertEqual(trust, [{"profile": "remove_fixture_guard", "uses": 1, "successes": 1, "score": 1.0}])
        self.command("reset")
        summary = self.command("autopilot", scenario="guard")
        self.assertIn("memory", {row["id"] for row in summary["branches"]})
        memory = next(row for row in self.incident()["branches"] if row["id"] == "memory")
        self.assertEqual(memory["status"], "verified")
        self.assertEqual(memory["provenance"]["trust"]["successes"], 1)

    def test_sla_escalates_once_when_overdue(self):
        self.command("autopilot", scenario="guard")
        later = time.time() + 10_000
        self.runtime.read(self.runtime.agents.sla.watch, later)
        self.runtime.read(self.runtime.agents.sla.watch, later + 1)
        self.assertEqual(len(self.events("escalated")), 1)
        self.assertEqual(self.incident()["sla"]["priority"], "P0")
        self.assertTrue(self.messages("sla", "human"))

    def test_bad_routing_is_rejected(self):
        with self.assertRaises(LabError):
            self.command("autopilot", scenario="guard", routing="anything")

    def test_autopilot_over_http(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler(self.runtime, set()))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        client = HTTPConnection("127.0.0.1", server.server_port, timeout=4)
        client.request("POST", "/autopilot", body=json.dumps({"scenario": "guard"}),
                       headers={"Content-Type": "application/json", "X-Nexus-Operator": "local"})
        self.assertEqual(client.getresponse().status, 202)
        client.close()
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            state = json.loads(self.runtime.view)
            if state["incident"] and state["incident"]["status"] == "awaiting approval" and not state["busy"]:
                break
            time.sleep(.1)
        self.assertEqual(json.loads(self.runtime.view)["incident"]["status"], "awaiting approval")
        self.assertEqual(len(json.loads(self.runtime.view)["agents"]), 8)


class GroqRunner(unittest.TestCase):
    """groq_runner.py against a local fake Groq server: no internet and no real key."""

    def setUp(self):
        self.requests = []
        self.replies = []
        test = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_POST(self):
                test.requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                status, body = test.replies.pop(0)
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def run_runner(self, model, **env):
        environment = {key: value for key, value in os.environ.items() if not key.startswith("GROQ_")}
        environment.update(GROQ_API_KEY="test-key", GROQ_MODEL=model,
                           GROQ_BASE_URL=f"http://127.0.0.1:{self.server.server_port}/openai/v1", **env)
        line = json.dumps({"instructions": "Return only JSON.", "evidence": "{}", "maxTokens": 720}) + "\n"
        done = subprocess.run([sys.executable, str(Path(__file__).with_name("groq_runner.py"))], input=line,
                              text=True, capture_output=True, timeout=20, env=environment, check=True)
        return json.loads(done.stdout)

    OK = (200, {"choices": [{"message": {"content": '{"steps": []}'}}], "usage": {"prompt_tokens": 9, "completion_tokens": 4}})
    EMPTY = (400, {"error": {"message": "Failed to validate JSON.", "code": "json_validate_failed", "failed_generation": ""}})

    def test_reasoning_model_settings(self):
        self.replies.append(self.OK)
        reply = self.run_runner("openai/gpt-oss-120b")
        self.assertIsNone(reply["error"])
        body = self.requests[0]
        self.assertEqual((body["max_completion_tokens"], body["reasoning_effort"], body["include_reasoning"]),
                         (2048, "low", False))
        self.assertNotIn("max_tokens", body)

    def test_other_models_get_no_reasoning_settings(self):
        self.replies.append(self.OK)
        self.run_runner("llama-3.3-70b-versatile", GROQ_MAX_TOKENS="1024")
        body = self.requests[0]
        self.assertNotIn("reasoning_effort", body)
        self.assertEqual(body["max_completion_tokens"], 1024)

    def test_empty_generation_is_retried_with_a_bigger_budget(self):
        self.replies.extend([self.EMPTY, self.OK])
        reply = self.run_runner("openai/gpt-oss-120b")
        self.assertIsNone(reply["error"])
        self.assertEqual([body["max_completion_tokens"] for body in self.requests], [2048, 4096])

    def test_repeated_empty_generation_reports_the_error(self):
        self.replies.extend([self.EMPTY, self.EMPTY])
        reply = self.run_runner("openai/gpt-oss-120b")
        self.assertIn("json_validate_failed", reply["error"])
        self.assertIsNone(reply["content"])


if __name__ == "__main__":
    unittest.main()

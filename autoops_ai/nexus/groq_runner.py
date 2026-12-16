#!/usr/bin/env python3
"""Groq model runner for AutoOps Nexus.

Speaks the same one-line JSON protocol as on_device.swift, so the Nexus runtime can use it
through NEXUS_MODEL_RUNNER without other changes.

Input line:  {"instructions": str, "evidence": str, "maxTokens": int}
Output line: {"content", "promptTokens", "instructionTokens", "returnedTokens",
              "generationMs", "error", "provider", "model"}

Settings come from the environment:
  GROQ_API_KEY           required, never commit it
  GROQ_MODEL             optional, defaults to DEFAULT_MODEL below; check the Groq console for current models
  GROQ_MAX_TOKENS        optional completion budget, default 2048 (never below the request's maxTokens)
  GROQ_REASONING_EFFORT  optional for gpt-oss models: low (default), medium or high
  GROQ_BASE_URL          optional, used by tests to point at a local fake server
  GROQ_TIMEOUT           optional seconds, default 15 (the Nexus runtime kills the runner after 20)

gpt-oss models reason before they answer, and that reasoning uses the completion budget.
With a small budget the model can run out before writing any JSON, and Groq then returns
HTTP 400 json_validate_failed with an empty failed_generation. The runner therefore uses a
larger budget, low reasoning effort, and retries once with double the budget on that error.

Only the Python standard library is used, so Nexus stays dependency-free.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request

DEFAULT_MODEL = "llama-3.3-70b-versatile"
DEFAULT_MAX_TOKENS = 2048
MAX_TOKENS_CAP = 8192
DEFAULT_BASE_URL = "https://api.groq.com/openai/v1"
PROVIDER = "Groq"


def result(content=None, prompt=None, returned=None, millis=None, error=None, model=None):
    return {"content": content, "promptTokens": prompt, "instructionTokens": 0 if prompt is not None else None,
            "returnedTokens": returned, "generationMs": millis, "error": error,
            "provider": PROVIDER, "model": model}


def call(key, model, instructions, evidence, budget):
    """One chat completion. Returns (payload, None) or (None, error text)."""
    body = {
        "model": model,
        "messages": [{"role": "system", "content": instructions},
                     {"role": "user", "content": evidence}],
        "temperature": 0,
        "max_completion_tokens": budget,
        "response_format": {"type": "json_object"},
    }
    if "gpt-oss" in model:
        body["reasoning_effort"] = os.environ.get("GROQ_REASONING_EFFORT", "low")
        body["include_reasoning"] = False
    base = (os.environ.get("GROQ_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
    http_request = urllib.request.Request(
        base + "/chat/completions", data=json.dumps(body).encode(), method="POST",
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                 "User-Agent": "autoops-nexus-groq-runner/1.0"})
    try:
        with urllib.request.urlopen(http_request, timeout=float(os.environ.get("GROQ_TIMEOUT", "15"))) as response:
            return json.loads(response.read().decode()), None
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:300]
        return None, f"Groq HTTP {exc.code}: {detail}"
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return None, f"Groq request failed: {exc}"


def ask(request):
    model = os.environ.get("GROQ_MODEL") or DEFAULT_MODEL
    key = os.environ.get("GROQ_API_KEY")
    if not key:
        return result(error="GROQ_API_KEY is not set.", model=model)
    try:
        instructions = str(request["instructions"])
        evidence = str(request["evidence"])
        budget = max(int(request.get("maxTokens", 720)), int(os.environ.get("GROQ_MAX_TOKENS", DEFAULT_MAX_TOKENS)))
    except (KeyError, TypeError, ValueError):
        return result(error="The runner request is missing instructions or evidence.", model=model)

    started = time.monotonic()
    payload, error = call(key, model, instructions, evidence, budget)
    if error and "json_validate_failed" in error and budget < MAX_TOKENS_CAP:
        # Most often the model used its whole budget reasoning and wrote no JSON. Try once more with room.
        payload, error = call(key, model, instructions, evidence, min(budget * 2, MAX_TOKENS_CAP))
    if error:
        return result(error=error, model=model)
    millis = round((time.monotonic() - started) * 1000, 2)
    try:
        content = payload["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        return result(error="Groq returned no message content.", millis=millis, model=model)
    usage = payload.get("usage") or {}
    prompt, returned = usage.get("prompt_tokens"), usage.get("completion_tokens")
    return result(content=content,
                  prompt=prompt if type(prompt) is int else None,
                  returned=returned if type(returned) is int else None,
                  millis=millis, model=model)


def main():
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            request = json.loads(line)
            reply = ask(request) if isinstance(request, dict) else result(error="The request must be a JSON object.")
        except ValueError:
            reply = result(error="The request line is not valid JSON.")
        sys.stdout.write(json.dumps(reply, sort_keys=True) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()

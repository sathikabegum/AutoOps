#!/usr/bin/env python3
"""Groq model runner for AutoOps Nexus.

Speaks the same one-line JSON protocol as on_device.swift, so the Nexus runtime can use it
through NEXUS_MODEL_RUNNER without other changes.

Input line:  {"instructions": str, "evidence": str, "maxTokens": int}
Output line: {"content", "promptTokens", "instructionTokens", "returnedTokens",
              "generationMs", "error", "provider", "model"}

Settings come from the environment:
  GROQ_API_KEY   required, never commit it
  GROQ_MODEL     optional, defaults to DEFAULT_MODEL below; check the Groq console for current models
  GROQ_BASE_URL  optional, used by tests to point at a local fake server
  GROQ_TIMEOUT   optional seconds, default 15 (the Nexus runtime kills the runner after 20)

Only the Python standard library is used, so Nexus stays dependency-free.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request

DEFAULT_MODEL = "llama-3.3-70b-versatile"
DEFAULT_BASE_URL = "https://api.groq.com/openai/v1"
PROVIDER = "Groq"


def result(content=None, prompt=None, returned=None, millis=None, error=None, model=None):
    return {"content": content, "promptTokens": prompt, "instructionTokens": 0 if prompt is not None else None,
            "returnedTokens": returned, "generationMs": millis, "error": error,
            "provider": PROVIDER, "model": model}


def ask(request):
    model = os.environ.get("GROQ_MODEL") or DEFAULT_MODEL
    key = os.environ.get("GROQ_API_KEY")
    if not key:
        return result(error="GROQ_API_KEY is not set.", model=model)
    try:
        instructions = str(request["instructions"])
        evidence = str(request["evidence"])
        max_tokens = int(request.get("maxTokens", 720))
    except (KeyError, TypeError, ValueError):
        return result(error="The runner request is missing instructions or evidence.", model=model)

    body = json.dumps({
        "model": model,
        "messages": [{"role": "system", "content": instructions},
                     {"role": "user", "content": evidence}],
        "temperature": 0,
        "max_tokens": max_tokens,
        "response_format": {"type": "json_object"},
    }).encode()
    base = (os.environ.get("GROQ_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
    http_request = urllib.request.Request(
        base + "/chat/completions", data=body, method="POST",
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                 "User-Agent": "autoops-nexus-groq-runner/1.0"})
    started = time.monotonic()
    try:
        with urllib.request.urlopen(http_request, timeout=float(os.environ.get("GROQ_TIMEOUT", "15"))) as response:
            payload = json.loads(response.read().decode())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:300]
        return result(error=f"Groq HTTP {exc.code}: {detail}", model=model)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return result(error=f"Groq request failed: {exc}", model=model)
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

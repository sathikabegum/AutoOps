"""Loopback HTTP API, server-sent snapshots and downloads for the Nexus dashboard."""
import argparse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import signal
from pathlib import Path
import time
from urllib.parse import parse_qs, urlsplit

from .journal import canonical
from .k8s_fixture import cleanup_stale_namespaces, register_kubernetes
from .metrics import CONTENT_TYPE, render
from .runtime import LabError, Runtime, require

COMMANDS = {"settings", "start", "probe", "investigate", "refresh", "propose", "step", "compile",
            "compare", "review", "execute", "retrieve", "reset", "stop", "autopilot"}
ROOT = Path(__file__).resolve().parents[2]


def report(record):
    lines = [f"# AutoOps Nexus Incident {record['id']}", "", "Recorded local execution evidence",
             f"Journal integrity: {'passed' if record['integrity'] else 'failed'}", ""]
    cert = record["certificate"]
    if cert:
        lines += [f"Result: {'verified' if cert['outcome']['passed'] else 'failed'}",
                  f"Approval: {cert['approval']['approver']}", f"Plan SHA-256: {cert['compiled_hash']}",
                  f"Record SHA-256: {cert['hash']}", f"Rollback: {cert['outcome']['rollback']}", "",
                  "## Action transitions", ""]
        lines += [f"- {row['action']}: {row['expected']} → {row['desired']}" for row in cert["outcome"]["mutations"]]
        lines += ["", "## Functional outcomes", ""]
        lines += [f"- {name}: {'passed' if row['ok'] else 'failed'}" for name, row in cert["outcome"]["final"]["services"].items()]
    lines += ["", "## Incident timeline", ""]
    lines += [f"- {row['sequence']}. {row['detail']['summary']}" for row in record["events"]]
    return "\n".join(lines) + "\n"


def handler(runtime, allowed_origins):
    class API(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def handle(self):
            try:
                super().handle()
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, *_args):
            pass

        def send(self, data, status=HTTPStatus.OK, content_type="application/json", filename=None):
            body = (canonical(data) if content_type == "application/json" else data).encode()
            self.send_response(status)
            self.send_header("Content-Type", f"{content_type}; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            if filename:
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            url = urlsplit(self.path)
            query = parse_qs(url.query)
            try:
                if url.path == "/state":
                    self.send(json.loads(runtime.view))
                elif url.path == "/stream":
                    self.stream()
                elif url.path == "/health":
                    self.send({"ok": True})
                elif url.path == "/analytics":
                    self.send(runtime.read(runtime.analytics))
                elif url.path == "/metrics":
                    self.send(runtime.read(render, runtime), content_type=CONTENT_TYPE)
                elif url.path in ("/replay", "/report", "/record", "/copilot"):
                    key = query.get("id", [""])[0]
                    require(len(key) == 11 and key.startswith("NX-") and all(c in "0123456789ABCDEF" for c in key[3:]),
                            "Select a valid incident ID.")
                    if url.path == "/copilot":
                        question = query.get("q", [""])[0]
                        require(0 < len(question) <= 500, "Enter a question of at most 500 characters.")
                        self.send(runtime.read(runtime.copilot, key, question))
                        return
                    record = runtime.read(runtime.replay, key)
                    if url.path == "/report":
                        self.send(report(record), content_type="text/markdown", filename=f"{key}-report.md")
                    elif url.path == "/record":
                        self.send(record, filename=f"{key}-evidence.json")
                    else:
                        self.send(record)
                else:
                    self.send({"error": "Unknown Nexus route."}, HTTPStatus.NOT_FOUND)
            except (BrokenPipeError, ConnectionResetError):
                pass
            except LabError as exc:
                self.send({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            except (ValueError, OSError) as exc:
                self.send({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)

        def do_POST(self):
            name = urlsplit(self.path).path.strip("/")
            if name not in COMMANDS:
                self.send({"error": "Unknown Nexus command."}, HTTPStatus.NOT_FOUND)
                return
            try:
                origin = self.headers.get("Origin")
                require(self.headers.get("X-Nexus-Operator") == "local" and (not origin or origin in allowed_origins),
                        "Command requires a same-origin local operator request.")
                require(self.headers.get_content_type() == "application/json", "Send a JSON request body.")
                length = int(self.headers.get("Content-Length", "0"))
                require(0 < length <= 16384, "Invalid command body length.")
                payload = json.loads(self.rfile.read(length))
                require(isinstance(payload, dict), "The command body must be a JSON object.")
                canonical(payload)
                deferred = name in {"compare", "execute", "autopilot"}
                result = runtime.command(name, payload, async_job=deferred)
                self.send(result if not deferred else {"accepted": True},
                          HTTPStatus.ACCEPTED if deferred else HTTPStatus.OK)
            except (LabError, ValueError, OverflowError, RecursionError) as exc:
                self.send({"error": str(exc)}, HTTPStatus.CONFLICT if isinstance(exc, LabError) else HTTPStatus.BAD_REQUEST)
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as exc:
                self.send({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)

        def stream(self):
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache, no-transform")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            self.wfile.write(b"retry: 600\n\n")
            self.wfile.flush()
            previous = -1
            deadline = time.monotonic() + 45
            while not runtime.closed.is_set() and time.monotonic() < deadline:
                with runtime.change:
                    runtime.change.wait_for(lambda: runtime.serial != previous or runtime.closed.is_set(), timeout=5)
                    sequence, view = runtime.serial, runtime.view
                data = f"id: {sequence}\ndata: {view}\n\n" if sequence != previous else ": heartbeat\n\n"
                self.wfile.write(data.encode())
                self.wfile.flush()
                previous = sequence

    return API


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", default=8747, type=int)
    parser.add_argument("--ui-port", default=3001, type=int)
    parser.add_argument("--journal", default=ROOT / "autoops_ai/nexus/.state/journal.sqlite3", type=Path)
    parser.add_argument("--model-runner", type=Path)
    args = parser.parse_args()
    args.journal.parent.mkdir(parents=True, exist_ok=True)
    # A plain kill (SIGTERM, as the launcher sends) shuts down like Ctrl+C, so lab copies are cleaned up.
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    if os.environ.get("NEXUS_KUBERNETES") == "1":
        register_kubernetes()
        print("Kubernetes lab enabled (kind-autoops only)", flush=True)
        stale = cleanup_stale_namespaces()
        if stale:
            print(f"Removed {len(stale)} namespace(s) left by an earlier run: {', '.join(stale)}", flush=True)
    origins = {f"http://{host}:{port}" for host in ("localhost", "127.0.0.1") for port in (args.port, args.ui_port)}
    runtime = Runtime(args.journal, str(args.model_runner.resolve()) if args.model_runner else None)
    try:
        with ThreadingHTTPServer(("127.0.0.1", args.port), handler(runtime, origins)) as server:
            print(f"Nexus local API http://127.0.0.1:{server.server_port}", flush=True)
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        runtime.close()


if __name__ == "__main__":
    main()

# AutoOps Nexus

*An Interactive Evidence-Grounded Infrastructure Remediation Platform*

**Diagnose. Simulate. Verify. Approve. Recover.**

![Python 3.10 or newer](https://img.shields.io/badge/Python-3.10%2B-3776AB) ![Node.js 22 or newer](https://img.shields.io/badge/Node.js-22%2B-43853D) ![Default mode: offline](https://img.shields.io/badge/Default%20mode-Offline-8B623F)

AutoOps Nexus shows how an infrastructure repair moves from a failed functional check to a verified recovery. The local laboratory monitors an owned SQLite workload and loopback HTTP services. It gathers evidence through read-only probes, ranks the remaining hypotheses, and binds candidate repairs to observed targets and state.

OpsForge checks each proposed action against a closed catalogue, fresh evidence, dependency order, and rollback preconditions. The laboratory compares candidates in isolated sibling workloads reconstructed from the same fault state. An operator can approve one eligible, sandbox-verified plan for the live lab. The runtime then checks real database writes and service responses, along with independent controls. A deterministic candidate can be preferable when it delivers the same verified outcome with fewer mutations or lower inference overhead.

**Local website:** [http://127.0.0.1:3001/nexus](http://127.0.0.1:3001/nexus) · **API health:** [http://127.0.0.1:8747/health](http://127.0.0.1:8747/health)

## Quick Start

On macOS or Linux, install Git, Python **3.10+**, and Node.js **22+** with npm, then run:

```sh
git clone https://github.com/reinamercy/AutoOps.git
cd AutoOps
npm --prefix autoops_ai/dashboard ci
./autoops_ai/nexus.sh
```

Open **[http://127.0.0.1:3001/nexus](http://127.0.0.1:3001/nexus)**. The default lab runs offline after installation. See [Windows PowerShell](#windows-powershell) for Windows setup.

## Agentic extension (branch `agentic-nexus`)

This branch adds an agent layer on top of Nexus for Phase II. It does not change the frozen paper experiments; `python3 -B -m autoops_ai.nexus.evaluate` gives the same outcomes as `main`.

| Agent | Job |
| --- | --- |
| Monitoring | Runs real functional checks and opens an incident |
| RCA | Picks the most informative read-only probe, repeats, abstains if unsure |
| SLA | Sets priority P0–P4, deadline and approval window; escalates when overdue |
| Planning | Memory → runbook → LLM → evidence planner; binds LLM plans to observed values; retries with Verifier feedback |
| Verifier | OpsForge checks and sandbox runs; sends rejected plans back to Planning |
| Execution | Runs the one approved plan live, verifies twice, rolls back on failure |
| Feedback | Keeps a trust score per repair profile |

**Evidence binding.** The LLM chooses which repairs to use and in what order; the Planning agent fills each step's target, current value, target value, rollback value and evidence citation from the observations. With *Compare all planners*, the sandbox shows the same model answer twice: **Direct model** (as written) and **Model + evidence binding**, at no extra inference cost.

In **Chaos Laboratory**, choose a fault and **Run with agents**. *Rules first* calls the LLM only when no rule-based plan is admissible. *Compare all planners* sends every planner to the sandbox. Agent hand-offs and decisions appear in **Agent Observatory**. A human still approves every live repair.

To use Groq as the LLM planner:

```sh
chmod +x autoops_ai/nexus/groq_runner.py
export GROQ_API_KEY=...            # never commit it
export GROQ_MODEL=openai/gpt-oss-120b
NEXUS_MODEL_RUNNER="$PWD/autoops_ai/nexus/groq_runner.py" ./autoops_ai/nexus.sh
```

### Kubernetes faults on the local kind cluster

Optional. With `NEXUS_KUBERNETES=1`, every lab copy (live and each sandbox branch) also gets its own namespace on the kind cluster with an `orders` nginx deployment and service, and four more faults appear in Chaos Laboratory: **Bad image tag (ImagePullBackOff)**, **Crashing release (CrashLoopBackOff)**, **Memory limit too low (OOMKilled)** and **Deployment scaled to zero**. The agents diagnose them from pod states, OpsForge accepts three new capabilities (roll back release, restore memory limit, restore replicas) with integer from/to/undo values, candidate fixes run in sandbox namespaces that are deleted afterwards, and verification requires Ready pods plus a real HTTP response through the service.

Safety lock: every kubectl call is pinned to `~/.kube/autoops-kind.yaml` and the `kind-autoops` context, and Nexus refuses to start unless that context's API server is on this machine. Other clusters in your normal kubeconfig are never used.

```sh
# once
kind create cluster --name autoops --kubeconfig "$HOME/.kube/autoops-kind.yaml"
docker pull nginx:1.27 && kind load docker-image nginx:1.27 --name autoops
# each time
NEXUS_KUBERNETES=1 NEXUS_PYTHON=python3.12 ./autoops_ai/nexus.sh
```

A sandbox comparison waits for real pods, so it takes about a minute with *Rules first* and a few minutes with *Compare all planners*. The automated tests use `fake_kubectl.py`, a test double that never contacts a cluster.

### Metrics and Grafana

The API serves Prometheus metrics at `http://127.0.0.1:8747/metrics`: live service checks, the open incident and its SLA priority, recoveries, recovery time, OpsForge rejection reasons, planner outcomes, LLM tokens and trust scores. A ready-made Grafana dashboard reads them.

```sh
brew install prometheus grafana       # once
./autoops_ai/observability.sh         # second terminal, while Nexus is running; Ctrl+C stops both
```

Open **http://127.0.0.1:3100** for the AutoOps Nexus dashboard (Prometheus is on `127.0.0.1:9091`). Both listen on loopback only, keep their data in `autoops_ai/observability/.state`, and are not installed as background services.

Tests: `python3 -B -m unittest autoops_ai.nexus.test_nexus autoops_ai.nexus.test_agents autoops_ai.nexus.test_metrics autoops_ai.nexus.test_k8s`

## Screenshots

| Mission Control · Ivory & Espresso | Mission Control · Nexus Dark |
| --- | --- |
| ![Ivory and Espresso Mission Control with service topology and live telemetry](docs/assets/mission-control-ivory.webp) | ![Nexus Dark Mission Control with service topology and live telemetry](docs/assets/mission-control-dark.webp) |

![Parallel Recovery Laboratory comparing four branches after a compound database fault](docs/assets/parallel-recovery.webp)

## Features

| Workspace | What you can do |
| --- | --- |
| Mission Control | Monitor live functional probes and latency, navigate the interactive service topology, and open the current incident. |
| Chaos Laboratory and Judge Challenge | Run predefined single or compound faults on project-owned fixtures, inspect independent controls, and restore the healthy baseline. |
| Incident Intelligence and Agent Observatory | Follow adaptive read-only probes, inspect linked evidence beside the hypothesis matrix, and trace the stages of an investigation. |
| OpsForge Compiler and Plan Debugger | Reorder candidate steps, inspect validation failures, and compare the proposal with its compiled artifact. |
| Parallel Recovery Laboratory | Compare equivalent starting states, functional checks, mutations, inference overhead and recovery time. Inspect individual branch events and rollback details. |
| Approval Centre | Approve an eligible sandbox result, execute its exact plan once, and download the evidence or incident report. |
| Incident Time Machine and Recovery Memory | Replay recorded events and state changes. Inspect verified repairs and rebind compatible repairs to fresh evidence before another sandbox run. |
| Incident Copilot and Research Analytics | Ask supported, read-only questions about journal events, compare local lab outcomes, and inspect verified memory. Frozen study records are held separately. |

Use the header to switch between **Nexus Dark** and **Ivory & Espresso**. Display settings remembers appearance and Compact or Comfortable density. The topology supports pan, zoom, dependency inspection and fullscreen.

## Architecture

```mermaid
flowchart TD
    UI["Next.js dashboard"] <-->|"JSON and server-sent events"| API["Python loopback API"]
    API --> LAB["Live SQLite and HTTP fixtures"]
    LAB --> PROBE["Functional checks and read-only probes"]
    PROBE --> DIAG["Deterministic hypothesis reduction"]
    DIAG --> PLAN["Evidence-bound planner and deterministic reference"]
    DIAG -->|"Optional"| LLM["Apple Foundation Models: proposal only"]
    PLAN --> COMP["OpsForge: deterministic validation"]
    LLM --> COMP
    COMP --> SANDBOX["Isolated branches from equivalent starting states"]
    SANDBOX --> ORACLE["Functional oracle and independent controls"]
    ORACLE --> APPROVAL["Operator approval for one eligible plan"]
    APPROVAL --> EXEC["Recheck and consume approval, then execute"]
    EXEC --> LAB
    EXEC --> VERIFY["Verify recovery or roll back"]
    PROBE --> JOURNAL["Hash-linked SQLite journal"]
    SANDBOX --> JOURNAL
    VERIFY --> JOURNAL
    JOURNAL --> API
    JOURNAL --> MEMORY["Verified recovery memory"]
    MEMORY -->|"Bind to fresh evidence and revalidate"| COMP
```

The optional LLM proposes a plan. The runtime handles probing, compilation, execution, and verification deterministically. Replay reads stored events and does not invoke a model.

## Technology

| Layer | Stack |
| --- | --- |
| Frontend | Next.js 16 App Router, React 19, TypeScript, Tailwind CSS and React Icons. The lockfile pins the dependency graph. |
| Backend | Python standard library, including `http.server`, worker threads and `sqlite3`. |
| State | Disposable SQLite fixtures plus a local SQLite event journal and recovery memory. |
| Inference | Offline evidence and rule-based candidates by default. Optional Apple Foundation Models on a compatible Mac. |
| Visualization | Interactive SVG service topology and telemetry charts rendered by React. |
| Realtime | JSON commands through a same-origin proxy and server-sent event snapshots. |
| Tests | Python `unittest`, ESLint and production build, and a Chromium DevTools Protocol end-to-end check. |
| Runtime | Single-host application bound to loopback. The isolated fixtures use separate local state and ephemeral ports. |

## Prerequisites

- Git, Python **3.10+** with the standard `sqlite3` module, and Node.js **22+** with its bundled npm. The browser test uses Node’s built-in WebSocket.
- The one-command launcher uses Bash on macOS and Linux. Windows uses two PowerShell terminals.
- The base lab requires no virtual environment, pip packages, Docker, Kubernetes, PostgreSQL, Redis, API keys or model downloads. npm needs registry access or a populated cache at installation time. The default lab can run offline after installation.

## Launch options

A journal is created automatically on first start, and the fixtures initialize in temporary directories.

### macOS and Linux

Run from the repository root:

```sh
./autoops_ai/nexus.sh
```

Open **[http://127.0.0.1:3001/nexus](http://127.0.0.1:3001/nexus)**. Ctrl+C stops both processes.

For separate processes, open two terminals at the repository root:

```sh
# Terminal 1
python3 -B -m autoops_ai.nexus.server --port 8747 --ui-port 3001
```

```sh
# Terminal 2
npm --prefix autoops_ai/dashboard run dev -- --hostname 127.0.0.1
```

### Windows PowerShell

Run the following setup in PowerShell:

```powershell
git clone https://github.com/reinamercy/AutoOps.git
cd AutoOps
npm.cmd --prefix autoops_ai/dashboard ci
```

Then open two PowerShell terminals at the repository root:

```powershell
# Terminal 1
py -3 -B -m autoops_ai.nexus.server --port 8747 --ui-port 3001
```

```powershell
# Terminal 2
npm.cmd --prefix autoops_ai/dashboard run dev -- --hostname 127.0.0.1
```

Both setups serve the website on **port 3001** and the Python API on **port 8747**. The health endpoint returns `{"ok":true}`. There is no generated OpenAPI site.

## Configuration and execution modes

All variables are optional. Pass them as shell environment variables or use the backend flags shown above when starting Python directly. The launcher does not load a file automatically. For Bash, copy `.env.example` to `.env`, edit it, and run `set -a; . ./.env; set +a` before launching. In PowerShell set individual values, for example `$env:NEXUS_API_PORT = "8748"`.

| Variable | Default and scope |
| --- | --- |
| `NEXUS_UI_PORT` | `3001` for the Bash launcher. When using separate terminals, pass the same custom port to the frontend and to Python’s `--ui-port`. |
| `NEXUS_API_PORT` | `8747` for the launcher and frontend proxy. For manual runs set it in the frontend terminal and pass the same value to Python’s `--port`. |
| `NEXUS_PYTHON` | `python3` for the Bash launcher. Set this to a Python executable path or command name to override it. |
| `NEXUS_JOURNAL` | `autoops_ai/nexus/.state/journal.sqlite3` for the launcher. Choose a separate file for a new demonstration or use Python’s `--journal`. |
| `NEXUS_MODEL_RUNNER` | Unset for offline mode. Set it to the path of the optional local executable, or pass Python’s `--model-runner`. |

| Mode | Behavior |
| --- | --- |
| Live local laboratory | Executes real probes and fixture transitions on the current host after validation and approval. |
| Offline deterministic | The default planner mode in the live lab. The Direct model branch is marked unavailable. Other candidates remain usable without internet access. |
| Recorded replay | Reads snapshots from the selected journal. Run an incident first when using a new journal. |
| Optional live inference | A compatible Apple model can propose a candidate. The compiler and approval requirements still apply. Offline candidates remain available if the runner times out or fails. |

The included Apple adapter uses the `FoundationModels` SDK on an Apple Intelligence-capable Mac with Apple Intelligence enabled and the model ready. It takes no API key. From the repository root:

```sh
mkdir -p autoops_ai/nexus/.state
xcrun swiftc -parse-as-library autoops_ai/nexus/on_device.swift \
  -o autoops_ai/nexus/.state/nexus-apple-runner
NEXUS_MODEL_RUNNER="$PWD/autoops_ai/nexus/.state/nexus-apple-runner" ./autoops_ai/nexus.sh
```

For SDK and system availability, see [Apple’s Foundation Models documentation](https://developer.apple.com/documentation/foundationmodels/systemlanguagemodel).

## First incident

1. Open **Mission Control**. Select **Orders Database** and inspect its live check and dependencies.
2. Open **Chaos Laboratory**. Select the single fault **Incorrect database guard**, start the experiment, and open the incident. The database write probe should fail while the independent control stays healthy.
3. In **Incident Intelligence**, run a recommended read-only probe, then select **Run investigation**. Expand a hypothesis and select an evidence identifier to open its observation.
4. Choose **View proposal** to open **Plan Debugger** and select **Validate plan**. Inspect the accepted artifact or correct any compiler diagnostics.
5. Select **Run in sandbox**. In **Parallel Recovery Laboratory**, compare the candidate with the deterministic reference and observation branch. Open a branch to inspect initial and final checks.
6. In **Approval Centre**, approve the eligible plan, then execute it. Verify that the SQLite write/read succeeds and the independent controls stay healthy. The approval is consumed by execution.
7. Open **Incident Time Machine** and replay the recorded failure, approval and recovery. Return to Chaos Laboratory and select **Restore healthy baseline** before the next run.

### Five-minute judge demo

In **Judge Challenge**, select **Compound fault**, choose **Maintenance lock and database guard**, and start the experiment. Show the failed database check and healthy controls, then run investigation and generate the plan. In **Plan Debugger**, move guard removal before lock release and validate to show the dependency error. Apply the suggested order and validate again. Compare branches, approve the eligible plan and execute it. Finish with the functional verification and the journal replay. Use the default **Rule-based offline lab** to repeat this demonstration without internet access after installing dependencies.

## Tests

Run from the repository root. Substitute `py -3` for `python3` on Windows.

```sh
python3 -B -m unittest -v autoops_ai.nexus.test_nexus
python3 -B -m autoops_ai.nexus.evaluate
npm --prefix autoops_ai/dashboard run lint
npm --prefix autoops_ai/dashboard run build
```

The backend suite exercises fault recovery and abstention, compiler failures, rollback, approval binding, memory, and HTTP/SSE integration. The evaluation runs the owned fixtures and prints measured outcomes. Lint and the production build check the frontend source and types.

For browser end-to-end coverage, use a **separate, unused journal**. Start the lab with the following command, then open a dedicated blank Chromium window with remote debugging on the loopback interface:

```sh
NEXUS_JOURNAL=autoops_ai/nexus/.state/browser-check.sqlite3 ./autoops_ai/nexus.sh
```

On macOS:

```sh
"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
  --remote-debugging-address=127.0.0.1 --remote-debugging-port=9233 \
  --user-data-dir="$(mktemp -d)" about:blank
```

On Linux use your installed `google-chrome` or `chromium` executable with the same arguments. On Windows, start Chrome with those flags and use a new profile directory under `$env:TEMP`. In the backend terminal pass `--journal autoops_ai/nexus/.state/browser-check.sqlite3` to the Python command above.

From another terminal:

```sh
node autoops_ai/nexus/browser_check.mjs
```

This check covers navigation, both themes, density persistence, mobile topology, plan validation, branch comparison, approval, recovery, replay and reset. Set `NEXUS_LAYOUT_SWEEP=1` to add the four desktop viewport checks. An optional path argument saves screenshots. Set `NEXUS_BROWSER_URL` and `NEXUS_CHROME_URL` if using different local endpoints.

## Research

*Beyond Action Matching: Auditing LLM Remediation Metrics and Execution Failures in a SQLite Testbed* is the associated manuscript draft by Reina Mercy Ravi, Rahul Ramamoorthy, Sathika Begum M and Sankari S, Chennai Institute of Technology.

The study audits where action-name scores diverge from executable or verified repairs. In the evaluated fixtures, target binding, transition values and dependency order affected which plans could run. The deterministic reference recovered the eligible SQLite cases within the studied capability catalogue. The interactive Nexus dashboard, parallel comparison, approval interface and replay are later product-development work. The frozen experiments do not evaluate those extensions.

The manuscript’s public release and publication status are pending verification. The manuscript and frozen study records are held separately. The manuscript acknowledges OpenAI Codex assistance in writing, code and evidence verification.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| Backend exits during startup | Confirm `python3 --version` or `py -3 --version`. Verify that `python3 -c "import sqlite3"` succeeds and that the chosen journal directory is writable. |
| Dashboard shows an unavailable API | Open [the health endpoint](http://127.0.0.1:8747/health). Confirm the backend is running and that the frontend proxy’s `NEXUS_API_PORT` matches it. Browse by loopback. |
| A port is already in use | Stop the other service or run `NEXUS_UI_PORT=3002 NEXUS_API_PORT=8748 ./autoops_ai/nexus.sh`. For PowerShell use `--port 8748 --ui-port 3002` in the backend terminal and set `$env:NEXUS_API_PORT = "8748"` before running `npm.cmd --prefix autoops_ai/dashboard exec -- next dev --webpack --hostname 127.0.0.1 --port 3002` in the frontend terminal. |
| Direct model skipped or unavailable | The default offline mode skips model inference. No API key is configured. For optional Apple inference, check the executable path, Apple Intelligence availability and the branch’s reported error. |
| No incidents appear in replay | Start a lab experiment or select a journal that already contains recorded runs. |
| Database initialization or lock error | Use a writable directory and one backend per journal. Start with a fresh journal path if you need a clean demo while retaining old evidence. |
| npm installation fails | Confirm Node 22+, use the checked-in lockfile with `npm ci`, and check access to the npm registry or an already populated cache. |
| Experiment or repair is stopped | Use **Restore healthy baseline** to clear the stop and reset the owned workloads. Prior incident records remain available. |

## Security and scope

Keep the frontend, API and fixtures on loopback. Nexus is a single-operator lab for its owned fixtures, with no production identity or authorization system. Remediation uses typed actions against a fixed catalogue. The operator approval is bound to the sandbox-verified artifact and can only be used once. An emergency stop blocks new repair operations and requests rollback at the next checkpoint of an active repair.

The oracle tests the fixture’s SQLite write/read, data integrity, expected HTTP bodies and independent controls. The journal links recorded events with hashes and can detect inconsistencies within a record. Anyone who can replace the entire local journal can recalculate its hashes. Production use and generalization beyond the owned lab workloads have not been validated.

## Authors and acknowledgments

The associated research authors are listed above. The fixture adapters originate in the project’s research work and are included here to run the laboratory. No software license has been assigned in this release.

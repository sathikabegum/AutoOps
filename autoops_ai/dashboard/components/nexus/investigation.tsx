"use client";

import { useEffect, useRef, useState } from "react";
import { LuActivity, LuArrowRight, LuBoxes, LuCircleCheck, LuDatabase, LuEye, LuFlaskConical, LuHistory, LuNetwork, LuChevronDown,
  LuListChecks, LuPlay, LuRadio, LuRotateCcw, LuScanLine, LuShuffle, LuSquare, LuWorkflow } from "react-icons/lu";
import { Heading } from "./Nexus";
import { Badge, Empty, Events, formatTime, JsonView, ms, NextAction, Oracle, PanelTitle, pretty, Status } from "./ui";
import type { Command, Plan, Sla, State } from "./types";
import Topology from "./Topology";
import TelemetryChart from "./TelemetryChart";

type BaseProps = { state: State; command: Command; locked: boolean; go: (id: string) => void };

const scenarioNotes: Record<string, [string, string]> = {
  read_only: ["Blocks writes on the active SQLite connection.", "Reads stay available while the write probe fails."],
  lock: ["Holds a maintenance transaction open on the orders database.", "The writer reports a busy database."],
  guard: ["Installs a fixture trigger that rejects writes.", "Database writes fail even though the connection is healthy."],
  page_cap: ["Lowers the database page limit for the local fixture.", "The write probe runs out of capacity."],
  listener: ["Stops the owned order service listener.", "Direct and gateway probes fail."],
  route: ["Changes the loopback gateway path to a missing endpoint.", "Direct probes succeed while routed probes fail."],
  readonly_guard: ["Combines a read-only writer with a write-blocking trigger.", "The first failure can mask the second."],
  lock_guard: ["Combines a maintenance lock with a write-blocking trigger.", "The lock must be released before the trigger can be removed."],
  listener_route: ["Stops the listener and breaks the gateway route.", "Restoring only one dependency leaves the routed probe unhealthy."],
  ambiguous: ["Masks the binding needed to identify the lock holder.", "A write failure can be observed without a safe repair."],
  stale_alert: ["Replays an old alert against a healthy fixture.", "Current functional checks pass."],
  bad_image: ["Rolls the orders deployment to an image tag that does not exist.", "Pods sit in ErrImagePull / ImagePullBackOff and the service stops answering."],
  crashloop: ["Rolls the orders deployment to a release that exits on start.", "Pods restart repeatedly in CrashLoopBackOff."],
  oom: ["Lowers the orders memory limit below what the app needs.", "Containers are OOMKilled (exit 137) and keep restarting."],
  scaled_zero: ["Scales the orders deployment to zero replicas.", "No pods run, so the service has no endpoints."],
};
const targetName = (target: string) => target === "sqlite" ? "SQLite" : target === "http" ? "Loopback HTTP"
  : target === "kubernetes" ? "Kubernetes (kind)" : "Alert inspection";

export function Chaos({ state, command, locked, go, initialScenario = "" }: BaseProps & { initialScenario?: string }) {
  const initial = state.scenarios.find(row => row.id === initialScenario);
  const initialSegment = initial?.target ?? "any";
  const initialCompound = initial?.compound ?? false;
  const [segment, setSegment] = useState(initialSegment);
  const [compound, setCompound] = useState(initialCompound);
  const [selected, setSelected] = useState(initialScenario);
  const [monitorView, setMonitorView] = useState<"checks" | "topology">("checks");
  useEffect(() => {
    if (initialScenario) {
      setSelected(initialScenario);
      setSegment(initialSegment);
      setCompound(initialCompound);
    }
  }, [initialScenario, initialSegment, initialCompound]);
  const options = state.scenarios.filter(row => (segment === "any" || segment === row.target) && row.compound === compound);
  const fault = options.some(row => row.id === selected) ? selected : options[0]?.id;
  const incident = state.incident;
  const running = Boolean(incident && !["recovered", "reset"].includes(incident.status));
  const [routing, setRouting] = useState<"rules_first" | "compare_all">("rules_first");
  const launch = (scenario: string) => command("start", { scenario, target: segment, compound });
  const autopilot = async (scenario: string) => {
    if (await command("autopilot", { scenario, target: segment, compound, routing })) go("observatory");
  };
  const chosen = options.find(row => row.id === fault);
  return <>
    <Heading title={state.challenge ? "Judge Challenge" : "Chaos Laboratory"} description="Apply a controlled fault to a real, disposable local workload.">
      {state.challenge && <Badge tone="cyan" dot>Challenge mode</Badge>}
      <button className="nx-button" disabled={locked} onClick={() => command("reset")}><LuRotateCcw /> Restore healthy baseline</button>
    </Heading>
    {state.challenge && <div className="nx-journey" aria-label="Challenge workflow">
      {["chaos", "incident", "debugger", "parallel", "approval", "time"].map((key, i) =>
        <button key={key} className={i === 0 ? "active" : ""} onClick={() => go(key)}>
          {["Inject", "Investigate", "Edit plan", "Compare", "Authorize", "Replay"][i]}{i < 5 && <LuArrowRight />}
        </button>)}
    </div>}
    <div className="nx-chaos-layout">
      <section className="nx-panel">
        <PanelTitle icon={<LuFlaskConical />} title="Experiment Configuration" subtitle="Select a scenario for the isolated workload." />
        <div className="nx-panel-body nx-form-stack">
          <fieldset><legend>Fault complexity</legend><div className="nx-segment">
            <button aria-pressed={!compound} onClick={() => setCompound(false)}>Single fault</button>
            <button aria-pressed={compound} onClick={() => { setCompound(true); if (segment === "alert" || segment === "kubernetes") setSegment("any"); }}>Compound fault</button>
          </div></fieldset>
          <label className="nx-field">Target workload<select value={segment} onChange={event => setSegment(event.target.value)}>
            <option value="any">All owned workloads</option><option value="sqlite">SQLite orders database</option>
            <option value="http">Loopback HTTP services</option>
            {state.scenarios.some(row => row.target === "kubernetes") && <option value="kubernetes" disabled={compound}>Kubernetes orders app (kind)</option>}
            <option value="alert" disabled={compound}>Alert inspection</option></select></label>
          <fieldset>
            <legend>Fault scenario</legend>
            {options.length ? <div className="nx-scenario-list">{options.map(row =>
              <label className="nx-scenario" key={row.id}>
                <input type="radio" name="nexus-scenario" value={row.id} checked={fault === row.id} onChange={() => setSelected(row.id)} />
                <span className="nx-scenario-mark">{row.target === "sqlite" ? <LuDatabase /> : row.target === "http" ? <LuNetwork /> : row.target === "kubernetes" ? <LuBoxes /> : <LuRadio />}</span>
                <span><strong>{row.title}</strong><small>{targetName(row.target)} · {row.compound || row.id === "ambiguous" ? "Advanced" : "Introductory"}</small></span>
              </label>)}</div> : <div className="nx-quiet">No scenarios match this workload.</div>}
          </fieldset>
          {chosen && <div className="nx-scenario-preview">
            <div><strong>{chosen.title}</strong><Badge tone="neutral">{chosen.target === "alert" ? "Recorded alert fixture" : "Live local fixture"}</Badge></div>
            <p>{scenarioNotes[chosen.id]?.[0]}</p><small>{scenarioNotes[chosen.id]?.[1]}</small>
          </div>}
          <fieldset><legend>Agent planning</legend><div className="nx-segment">
            <button aria-pressed={routing === "rules_first"} onClick={() => setRouting("rules_first")}>Rules first</button>
            <button aria-pressed={routing === "compare_all"} onClick={() => setRouting("compare_all")}>Compare all planners</button>
          </div><small className="nx-quiet">{routing === "rules_first" ? "The LLM is asked only when memory and the runbook have no admissible plan."
            : "Memory, runbook, LLM and evidence planner all go to the sandbox."}</small></fieldset>
          <div className="nx-actions">
            <button className="nx-button nx-primary" disabled={!fault || running || locked || state.stopped} onClick={() => fault && autopilot(fault)}><LuWorkflow /> Run with agents</button>
            <button className="nx-button" disabled={!fault || running || locked || state.stopped} onClick={() => fault && launch(fault)}><LuPlay /> Start experiment</button>
            <button className="nx-button" disabled={!options.length || running || locked || state.stopped} onClick={() => launch("random")}><LuShuffle /> Random challenge</button>
            <button className="nx-button" disabled={!running || locked || state.stopped} onClick={() => command("stop")}><LuSquare /> Stop experiment</button>
          </div>
        </div>
      </section>
      <div className="nx-work-stack">
        <div className="nx-segment nx-chaos-tabs" aria-label="Fault monitor view">
          <button aria-pressed={monitorView === "checks"} onClick={() => setMonitorView("checks")}>Functional checks</button>
          <button aria-pressed={monitorView === "topology"} onClick={() => setMonitorView("topology")}>Service topology</button>
        </div>
        {monitorView === "checks" ? <section className="nx-panel">
          <PanelTitle title="Live Fault Status" icon={<LuRadio />}>{incident?.sla && !["recovered", "reset"].includes(incident.status) && <SlaBadge sla={incident.sla} />}<Status status={incident?.status ?? "healthy"} /></PanelTitle>
          <div className="nx-panel-body">
            {incident && <div key={incident.id} className="nx-key-value nx-arrived"><span>{incident.id}</span><strong>{state.challenge ? "Challenge fixture" : state.scenarios.find(row => row.id === incident.fault)?.title}</strong></div>}
            <Oracle sample={state.sample} />
            {incident && <div className="nx-actions"><NextAction onClick={() => go("incident")}>Investigate incident</NextAction></div>}
            {incident && <details className="nx-data-details nx-fault-events"><summary>Fault events</summary>
              <div className="nx-fault-progress">{incident.events.filter(row => ["baseline", "fault_injected", "anomaly"].includes(row.kind)).map(row =>
                <div key={row.sequence}><i /><span>{row.detail.summary}</span><time>{formatTime(row.at)}</time></div>)}</div>
            </details>}
          </div>
        </section> : <Topology state={state} compact />}
      </div>
    </div>
  </>;
}

export function Intelligence({ state, command, locked, go, rebind }: BaseProps & { rebind: (plan: Plan) => void }) {
  const [selected, setSelected] = useState("");
  const evidencePanel = useRef<HTMLElement>(null);
  const incident = state.incident;
  const diagnosis = incident?.diagnosis;
  const evidence = incident?.evidence.find(row => row.id === selected) ?? incident?.evidence.at(-1);
  const history = incident?.events.filter(row => ["anomaly", "evidence", "hypotheses", "proposal"].includes(row.kind)) ?? [];
  const reductions = history.flatMap(row => row.kind === "hypotheses" && typeof row.detail.after === "number"
    ? [{ count: row.detail.after, seq: row.sequence, summary: row.detail.summary }] : []);
  const peak = Math.max(1, ...reductions.map(item => item.count));
  const writable = Boolean(incident && !["recovered", "reset", "execution_failed", "executing"].includes(incident.status) && !locked && !state.stopped);

  function openEvidence(id: string) {
    setSelected(id);
    const panel = evidencePanel.current;
    panel?.focus({ preventScroll: true });
    const bounds = panel?.getBoundingClientRect();
    const headerBottom = document.querySelector(".nx-topbar")?.getBoundingClientRect().bottom ?? 0;
    if (bounds && (bounds.top < headerBottom || bounds.top > window.innerHeight - 120)) {
      panel?.scrollIntoView({ block: "start" });
    }
  }

  function evidenceAt(sequence: number) {
    if (!incident) return;
    const nearest = incident.events.findLast(row => row.sequence <= sequence && row.kind === "evidence");
    const recorded = nearest?.detail.evidence;
    const id = recorded && typeof recorded === "object" && "id" in recorded && typeof recorded.id === "string"
      ? recorded.id : incident.evidence[0]?.id;
    if (id) openEvidence(id);
  }

  return <>
    <Heading title="Incident Intelligence" description="Trace symptoms, test hypotheses, and inspect their evidence.">
      {incident && <><button className="nx-button" disabled={!writable} onClick={() => command("refresh")}><LuRotateCcw /> Refresh evidence</button>
        <NextAction onClick={async () => {
          if (await command("investigate")) go("debugger");
        }} disabled={!writable}>Run investigation</NextAction></>}
    </Heading>
    {!incident || !diagnosis ? <section className="nx-panel nx-task-empty"><Empty title="No incident to investigate"
      action={<NextAction onClick={() => go("chaos")}>Open Chaos Laboratory</NextAction>}>Inject a fault to collect the first set of observations.</Empty></section> : <>
      <div className="nx-case-strip" aria-label="Incident summary">
        <span><small>Incident</small><strong className="nx-mono">{incident.id}</strong></span>
        <span><small>Severity</small><Badge tone={incident.severity === "high" ? "red" : "green"} dot>{incident.severity}</Badge></span>
        <span><small>Viable cause sets</small><strong>{diagnosis.count}</strong></span>
        <span><small>Decision</small><Status status={incident.status} /></span>
      </div>
      <div className="nx-investigation-workspace">
        <div className="nx-work-stack nx-investigation-main">
          <section className="nx-panel">
            <PanelTitle title="Diagnostic Hypotheses" icon={<LuScanLine />} />
            {reductions.length > 0 && <div className="nx-hypothesis-trend">
              <span>Viable cause sets</span><div aria-label="Hypothesis elimination by observation">
                {reductions.map((item, index) => <button key={item.seq} title={`${item.summary} · event ${item.seq}`}
                  onClick={() => evidenceAt(item.seq)} aria-label={`Inspect observation ${index + 1}, ${item.count} viable cause sets`}>
                  <i style={{ height: `${Math.max(3, item.count / peak * 24)}px` }} /><b>{item.count}</b>
                </button>)}
              </div>
            </div>}
            {diagnosis.hypotheses.length ? <div className="nx-hypothesis-matrix">
              <div className="nx-matrix-heading"><span>Hypothesis</span><span>Status</span><span>Support</span><span>Opposes</span><span>Missing</span><span /></div>
              {diagnosis.hypotheses.map(row => <details key={row.action} className="nx-matrix-row">
                <summary><strong>{row.label}</strong><Status status={row.status} />
                  <span title="Supporting observations">{row.support.length || "—"}</span>
                  <span title="Contradicting observations">{row.contradicts.length || "—"}</span>
                  <span title="Missing bindings">{row.missing.length || "—"}</span><LuChevronDown aria-hidden="true" />
                </summary>
                <div className="nx-matrix-details">
                  {([["Supports", row.support], ["Contradicts", row.contradicts]] as const).map(([label, ids]) => ids.length > 0 &&
                    <div key={label}><span>{label}</span>{ids.map(id => <button key={id} className="nx-inline" onClick={() => openEvidence(id)}>{id}</button>)}</div>)}
                  {row.missing.length > 0 && <div><span>Missing</span><strong>{row.missing.map(pretty).join(", ")}</strong></div>}
                  {!row.support.length && !row.contradicts.length && !row.missing.length && <span>No additional bindings for this hypothesis.</span>}
                </div>
              </details>)}
            </div> : <div className="nx-quiet">Current observations show no failed workload function.</div>}
          </section>
          <Topology state={state} compact />
          <details className="nx-panel nx-fold">
            <summary>Correlated Telemetry <LuChevronDown /></summary>
            <TelemetryChart samples={state.telemetry} compact />
          </details>
        </div>
        <div className="nx-work-stack nx-investigation-aside">
          <section className="nx-panel">
            <PanelTitle title="Read-only Probes" icon={<LuListChecks />} subtitle={`${incident.probes} of 6 diagnostic probes used`} />
            <div className="nx-panel-body">
              <progress className="nx-progress" aria-label="Diagnostic probe budget" value={incident.probes} max={6} />
              {diagnosis.probes.length ? <div className="nx-probe-queue">{diagnosis.probes.map((row, index) => <div className="nx-probe" key={row.id}>
                <div><strong>{row.label}</strong>{index === 0 && <Badge tone="cyan">Recommended</Badge>}
                  <p>{row.observation}</p><small>Cost {row.cost} · rules out at least {row.split} sets</small></div>
                <button className="nx-button nx-small" disabled={!writable} onClick={() => command("probe", { probe: row.id })}><LuPlay /> Run probe</button>
              </div>)}</div> : <p className="nx-muted">{diagnosis.safe ? "Required bindings are available." : "Diagnostic options are exhausted."}</p>}
            </div>
          </section>
          <section className="nx-panel nx-evidence-inspector" ref={evidencePanel} aria-label="Evidence Inspector" tabIndex={-1}>
            <PanelTitle title="Evidence Inspector" icon={<LuDatabase />} subtitle={evidence ? `${evidence.id} · ${formatTime(evidence.at)}` : undefined} />
            <div className="nx-panel-body">
              <div className="nx-evidence-strip">{incident.evidence.map(row => <button key={row.id} aria-pressed={evidence?.id === row.id} className={evidence?.id === row.id ? "selected" : ""}
                onClick={() => setSelected(row.id)} title={row.id}>{row.id.split("-").at(-1)}</button>)}</div>
              {evidence && <><p className="nx-evidence-summary" aria-live="polite">{evidence.summary}</p>
                <details className="nx-data-details" key={evidence.id}><summary>Raw observation</summary><JsonView value={evidence.data} /></details></>}
            </div>
          </section>
          <section className="nx-panel nx-remediation-summary">
            <PanelTitle title="Supported Remediation" icon={<LuWorkflow />} />
            <div className="nx-panel-body">
              <div className="nx-diagnosis-result"><span>{diagnosis.verdict}</span><strong>{diagnosis.forecast.map(pretty).join(" → ") || "No repair candidate"}</strong></div>
              <div className="nx-actions">
                <button className="nx-button nx-small" disabled={!writable} onClick={async () => { if (await command("propose")) go("debugger"); }}><LuEye /> View proposal</button>
                <button className="nx-button nx-small" disabled={!writable || !diagnosis.safe} onClick={() => command("retrieve")}><LuHistory /> Search verified memory</button>
              </div>
              {incident.lookup && <div className="nx-memory-lookup">
                {incident.lookup.hits.length ? incident.lookup.hits.map(entry => <div key={entry.source}><strong>{entry.source}</strong>
                  <span>{entry.overlap}/{entry.union} action overlap · {entry.reason}</span></div>) : <p>No verified local memory entries.</p>}
                {incident.lookup.plan && <button className="nx-button nx-small" onClick={() => rebind(incident.lookup!.plan!)}>Open rebound plan <LuArrowRight /></button>}
              </div>}
            </div>
          </section>
          <details className="nx-panel nx-fold nx-investigation-history">
            <summary><span>Investigation History <small>{history.length} events</small></span><LuChevronDown /></summary>
            <Events rows={history.slice().reverse()} select={row => evidenceAt(row.sequence)} />
          </details>
        </div>
      </div>
    </>}
  </>;
}

export function SlaBadge({ sla }: { sla: Sla }) {
  const tone = sla.overdue ? "red" : sla.level <= 1 ? "amber" : "neutral";
  // age_seconds is refreshed by the SLA agent on every telemetry tick, so render stays pure.
  const left = sla.deadline_seconds ? Math.max(0, Math.round((sla.deadline_seconds - sla.age_seconds) / 60)) : null;
  return <Badge tone={tone} dot>{sla.priority}{left !== null ? ` · ${sla.overdue ? "overdue" : `${left} min left`}` : ""}</Badge>;
}

type AgentNote = { sender?: string; to?: string; agent?: string; summary: string };

export function Observatory({ state, go }: { state: State; go: (id: string) => void }) {
  const [selected, setSelected] = useState("monitor");
  const incident = state.incident;
  const stage = incident?.stages[selected];
  const owner = state.agents?.find(agent => agent.stages.includes(selected));
  const notes = (incident?.events ?? []).filter(row => row.kind === "agent_message" || row.kind === "agent_decision").slice(-12).reverse();
  return <>
    <Heading title="Agent Observatory" description="Seven agents and the human operator, each owning part of the workflow.">
      {incident?.sla && !["recovered", "reset"].includes(incident.status) && <SlaBadge sla={incident.sla} />}
      <button className="nx-button" onClick={() => go("incident")}><LuScanLine /> Incident evidence</button>
    </Heading>
    {state.agents?.length ? <section className="nx-panel"><PanelTitle title="Agents" subtitle="Who owns which stage" icon={<LuWorkflow />} />
      <div className="nx-panel-body nx-agent-grid">{state.agents.map(agent => {
        const statuses = agent.stages.map(key => incident?.stages[key]?.status).filter(Boolean) as string[];
        const status = statuses.includes("blocked") ? "blocked" : statuses.includes("running") ? "running"
          : statuses.length && statuses.every(value => value === "done") ? "done" : statuses.length ? "waiting" : "idle";
        return <div key={agent.id} className="nx-agent-card"><div><strong>{agent.title}</strong><Status status={status} /></div>
          <small>{agent.role}</small></div>;
      })}</div></section> : null}
    <div className="nx-observatory-layout">
      <section className="nx-panel"><PanelTitle title="Processing Workflow" subtitle="Stage state is driven by runtime events" icon={<LuWorkflow />} />
        <ol className="nx-observatory-list" aria-label="Ordered workflow stages">{state.pipeline.map(([id, title], index) => {
          const current = incident?.stages[id];
          const row = Math.floor(index / 2);
          const column = (index + row) % 2 + 1;
          const direction = index % 2 ? "down" : column === 1 ? "right" : "left";
          const status = current?.status ?? (id === "monitor" ? "running" : "waiting");
          return <li key={id} data-edge={index < state.pipeline.length - 1 ? direction : undefined}
            data-status={status} style={{ gridRow: row + 1, gridColumn: column }}>
            <button className={selected === id ? "selected" : ""} onClick={() => setSelected(id)} aria-pressed={selected === id}>
              <span>{status === "done" ? <LuCircleCheck className="nx-green" /> : <LuActivity />}{title}</span>
              <span className="nx-observatory-meta"><small>{ms(current?.duration_ms)}</small><Status status={status} /></span>
            </button>
          </li>;
        })}</ol>
      </section>
      <div className="nx-work-stack">
      <section className="nx-panel"><PanelTitle title={state.pipeline.find(([id]) => id === selected)?.[1] ?? selected} icon={<LuRadio />}
        subtitle={[owner?.title, stage?.provider ?? "Deterministic component"].filter(Boolean).join(" · ")} />
        <div className="nx-panel-body">
          <p>{stage?.summary ?? (selected === "monitor" ? "The probe runner samples the local workload." : "Waiting for this stage to be reached.")}</p>
          <dl className="nx-detail-list"><dt>Duration</dt><dd>{ms(stage?.duration_ms)}</dd><dt>Tool calls</dt><dd>{stage?.tools?.join(", ") || "—"}</dd>
            <dt>Input evidence</dt><dd>{stage?.inputs?.join(", ") || "—"}</dd><dt>Output evidence</dt><dd>{stage?.outputs?.join(", ") || "—"}</dd>
            <dt>Model output tokens</dt><dd>{stage?.tokens ?? "—"}</dd></dl>
        </div>
      </section>
      {notes.length ? <section className="nx-panel"><PanelTitle title="Agent Messages" subtitle="Hand-offs and decisions, newest first" icon={<LuArrowRight />} />
        <ol className="nx-panel-body nx-agent-messages">{notes.map(row => {
          const note = row.detail as AgentNote;
          return <li key={row.sequence}><span className="nx-agent-route">{row.kind === "agent_message" ? `${note.sender} → ${note.to}` : `${note.agent} decided`}</span>
            <span>{note.summary}</span><time>{formatTime(row.at)}</time></li>;
        })}</ol></section> : null}
      {incident?.events.length ? <details className="nx-panel nx-fold" open><summary>Recent workflow events <LuChevronDown /></summary>
        <Events rows={incident.events.slice(-6).reverse()} />
      </details> : null}
      </div>
    </div>
  </>;
}

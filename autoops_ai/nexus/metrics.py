"""Prometheus text exposition for Nexus.

GET /metrics returns live service health and the current incident, plus totals derived from
the journal's recent window (the same incidents Research Analytics shows). Journal totals are
exported as gauges because the window is bounded and old incidents can drop out of it.
Standard library only.
"""
import json

CONTENT_TYPE = "text/plain; version=0.0.4"
SLA_NONE = -1


def _label(value):
    return str(value).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


class Exposition:
    def __init__(self):
        self.lines = []

    def metric(self, name, kind, help_text, samples):
        """samples: iterable of (labels dict, value). Metrics with no samples are still declared."""
        self.lines.append(f"# HELP {name} {help_text}")
        self.lines.append(f"# TYPE {name} {kind}")
        for labels, value in samples:
            if value is None:
                continue
            label_text = ",".join(f'{key}="{_label(val)}"' for key, val in sorted(labels.items()))
            self.lines.append(f"{name}{{{label_text}}} {float(value):g}" if label_text else f"{name} {float(value):g}")

    def text(self):
        return "\n".join(self.lines) + "\n"


def render(runtime):
    """Build the exposition. Call it on the runtime's owner thread (runtime.read)."""
    out = Exposition()
    state = json.loads(runtime.view)
    stats = runtime.analytics()
    sample = state.get("sample") or {}
    services = sample.get("services", {})
    names = {row["id"]: row["name"] for row in state.get("services", [])}

    out.metric("nexus_up", "gauge", "1 while the Nexus API is serving.", [({}, 1)])
    out.metric("nexus_service_up", "gauge", "1 if the service's latest functional check passed.",
               [({"service": key, "name": names.get(key, key)}, int(bool(row.get("ok")))) for key, row in services.items()])
    out.metric("nexus_service_check_ms", "gauge", "Duration of the service's latest functional check in milliseconds.",
               [({"service": key, "name": names.get(key, key)}, row.get("ms")) for key, row in services.items()])

    incident = state.get("incident") or {}
    active = bool(incident) and incident.get("status") not in ("recovered", "reset")
    sla = incident.get("sla") or {}
    out.metric("nexus_incident_active", "gauge", "1 while an incident is open.", [({}, int(active))])
    out.metric("nexus_incident_status", "gauge", "1 for the current incident's status.",
               [({"status": incident["status"]}, 1)] if incident else [])
    out.metric("nexus_sla_level", "gauge", "Priority of the open incident: 0 = P0 ... 4 = P4, -1 = none.",
               [({}, sla.get("level") if active and sla else SLA_NONE)])
    out.metric("nexus_sla_overdue", "gauge", "1 if the open incident is past its SLA deadline.",
               [({}, int(bool(active and sla.get("overdue"))))])

    recoveries = [value / 1000 for value in stats["recovery_ms"] if value is not None]
    window = "in the journal's recent window"
    out.metric("nexus_incidents", "gauge", f"Incidents {window}.", [({}, stats["incidents"])])
    out.metric("nexus_incidents_verified", "gauge", f"Incidents with a verified live recovery {window}.",
               [({}, stats["verified"])])
    out.metric("nexus_abstentions", "gauge", f"Incidents where the agents declined to act {window}.",
               [({}, stats["abstentions"])])
    out.metric("nexus_probes", "gauge", f"Read-only diagnostic probes run {window}.", [({}, stats["probes"])])
    out.metric("nexus_memory_reuses", "gauge", f"Recoveries that reused a verified memory fix {window}.",
               [({}, stats["memory_reuses"])])
    out.metric("nexus_model_tokens", "gauge", f"LLM tokens used {window}.", [({}, stats["model_tokens"])])
    out.metric("nexus_recovery_seconds_last", "gauge", "Duration of the most recent verified live recovery.",
               [({}, recoveries[0] if recoveries else None)])
    out.metric("nexus_recovery_seconds_avg", "gauge", f"Average verified live recovery time {window}.",
               [({}, sum(recoveries) / len(recoveries) if recoveries else None)])
    out.metric("nexus_opsforge_rejections", "gauge", f"OpsForge diagnostics by code {window}.",
               [({"code": code}, count) for code, count in sorted(stats["rejections"].items())])
    planners = sorted(stats["branches"].items())
    for field, help_text in (("attempts", "Candidate plans tested"), ("verified", "Candidate plans that recovered the sandbox"),
                             ("rejected", "Candidate plans rejected by OpsForge"),
                             ("unavailable", "Candidate plans that could not be produced")):
        out.metric(f"nexus_planner_{field}", "gauge", f"{help_text}, by planner, {window}.",
                   [({"planner": key}, row[field]) for key, row in planners])
    trust = state.get("trust") or []
    out.metric("nexus_trust_score", "gauge", "Share of live executions that succeeded, per repair profile.",
               [({"profile": row["profile"]}, row["score"]) for row in trust])
    out.metric("nexus_trust_uses", "gauge", "Live executions per repair profile.",
               [({"profile": row["profile"]}, row["uses"]) for row in trust])
    return out.text()

export type Health = { ok: boolean; ms: number | null };
export type Sample = {
  at: number;
  services: Record<string, Health>;
  sqlite: { primary_ok: boolean; error: string | null; primary_sentinel_ok: boolean; control_ok: boolean };
  http: { direct_status: number; gateway_status: number; control_status: number; delivery_ok: boolean; gateway_ok: boolean; control_ok: boolean };
  kubernetes?: { ok: boolean; category: string | null; reasons: string[]; desired: number; ready: number; http_status: number };
};
export type EventRow = {
  sequence: number; kind: string; at: number; hash: string; previous: string | null;
  detail: { summary: string } & Record<string, unknown>;
  snapshot: { status: string; telemetry: Sample; services: Record<string, Health> };
};
export type Step = {
  id: string; action: string; target: string;
  expected: number | null; desired: number | null; rollback: number | null;
  evidence: string[]; depends_on: string[];
};
export type Plan = { steps: Step[] };
export type Diagnostic = { code: string; message: string; step: string | null };
export type Compilation = {
  ok: boolean; diagnostics: Diagnostic[]; edges: [string, string][];
  original: Plan; compiled: (Plan & { verification: string[] }) | null;
  original_hash: string; compiled_hash: string | null; suggestion: Plan | null;
  checks: string[]; transformations: unknown[];
};
export type Evidence = { id: string; probe: string; at: number; data: unknown; summary: string };
export type Approval = { id: string; branch: string; hash: string; fingerprint: string; approver: string; expires: number };
export type Outcome = {
  passed: boolean; error: string | null; rollback: string; final: Sample;
  mutations: { action: string; expected: number; desired: number }[]; duration_ms: number | null;
};
export type Branch = {
  id: string; title: string; status: string; compilation: Compilation | null;
  provenance: { provider: string | null; error?: string; tokens?: number; total_tokens?: number | null; duration_ms?: number; raw?: string };
  timeline: { kind: string; detail: Record<string, unknown> }[];
  outcome: Outcome | null; before: Sample | null; equivalent: boolean | null; fingerprint: string | null;
};
export type Certificate = {
  hash: string; incident: string; initial_fingerprint: string; final_fingerprint: string; compiled_hash: string;
  outcome: Outcome; approval: Approval; evidence: Evidence[];
};
export type Stage = {
  status: string; summary: string; duration_ms?: number | null; provider?: string; agent?: string;
  tools?: string[]; inputs?: string[]; outputs?: string[]; tokens?: number;
};
export type Incident = {
  id: string; status: string; severity: string; fault: string; events: EventRow[];
  stages: Record<string, Stage>; evidence: Evidence[]; proposal: Plan | null;
  diagnosis: {
    count: number; safe: boolean; verdict: string; forecast: string[];
    hypotheses: { action: string; label: string; status: string; support: string[]; contradicts: string[]; missing: string[] }[];
    probes: { id: string; label: string; cost: number; split: number; permission: string; observation: string; freshness_seconds: number }[];
  } | null;
  branches: Branch[]; compilation: Compilation | null; recommendation: string | null; approval: Approval | null;
  certificate: Certificate | null; fingerprint: string | null; probes: number;
  opened_at?: number; sla: Sla | null;
  lookup: { source: string | null; plan: Plan | null; hits: { source: string; overlap: number; union: number; compatible: boolean; reason: string }[] } | null;
};
export type Sla = {
  priority: string; level: number; affected: string[]; deadline_seconds: number | null; deadline_at: number | null;
  approval_seconds: number; age_seconds: number; overdue: boolean; escalated: boolean; reason: string;
};
export type Agent = { id: string; title: string; role: string; stages: string[] };
export type Trust = { profile: string; uses: number; successes: number; score: number | null };
export type Service = { id: string; name: string; kind: string };
export type History = { id: string; at: number; status: string; scenario: string | null; events: number; verified: boolean; recovery_ms: number | null };
export type State = {
  environment: string; serial: number; mode: "offline" | "local"; model_available: boolean; challenge: boolean;
  sample: Sample; telemetry: Sample[]; incident: Incident | null; services: Service[]; edges: [string, string][];
  pipeline: [string, string][]; scenarios: { id: string; title: string; target: string; compound: boolean }[];
  catalogue: { action: string; label: string; effect: string; target: string; segment: string }[];
  busy: string | null; error: string | null; stopped: boolean; history: History[];
  memory: { incident: string; actions: string[]; at: number; certificate_hash: string; evidence: Evidence[] }[];
  agents: Agent[]; trust: Trust[];
  policy: string; capabilities: string;
};
export type Replay = { id: string; events: EventRow[]; integrity: boolean; certificate: Certificate | null; certificate_integrity: boolean | null };
export type Command = <T = unknown>(name: string, input?: Record<string, unknown>) => Promise<T | null>;

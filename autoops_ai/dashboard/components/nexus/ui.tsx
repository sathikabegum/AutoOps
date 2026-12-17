"use client";

import { ReactNode, useId } from "react";
import { LuArrowRight, LuCircleCheck, LuCircleDashed, LuRadio, LuTriangleAlert } from "react-icons/lu";
import type { EventRow, Sample } from "./types";

export const formatTime = (value: number) => new Date(value * 1000).toLocaleTimeString([], { hour12: false });
export const formatDate = (value: number) => new Date(value * 1000).toLocaleString();
export const short = (value?: string | null) => value ? value.slice(0, 12) : "—";
export const pretty = (value: string) => value.replace(/_/g, " ");
export const ms = (value?: number | null) => value == null ? "—" : `${value.toFixed(1)} ms`;

export function Badge({ children, tone = "neutral", dot = false }: { children: ReactNode; tone?: string; dot?: boolean }) {
  return <span className={`nx-badge tone-${tone}`}>{dot && <i aria-hidden="true" />}{children}</span>;
}

export function statusTone(status: string) {
  if (["done", "healthy", "recovered", "verified", "confirmed", "reset"].includes(status)) return "green";
  if (["blocked", "rejected", "failed", "execution_failed"].includes(status)) return "red";
  if (["running", "planning", "sandbox", "executing"].includes(status)) return "cyan";
  if (["awaiting approval", "investigating", "abstained", "plausible"].includes(status)) return "amber";
  return "neutral";
}

export function Status({ status }: { status: string }) {
  return <Badge tone={statusTone(status)} dot>{pretty(status)}</Badge>;
}

export function Empty({ title, children, action }: { title: string; children: ReactNode; action?: ReactNode }) {
  return <div className="nx-empty"><LuCircleDashed size={27} /><h3>{title}</h3><p>{children}</p>{action}</div>;
}

export function PanelTitle({ icon, title, subtitle, children }: { icon?: ReactNode; title: string; subtitle?: string; children?: ReactNode }) {
  return <div className="nx-panel-title">
    <div className="nx-panel-heading">{icon && <span className="nx-panel-icon">{icon}</span>}<div><h2>{title}</h2>{subtitle && <p>{subtitle}</p>}</div></div>
    {children && <div className="nx-panel-actions">{children}</div>}
  </div>;
}

export function JsonView({ value }: { value: unknown }) {
  const source = JSON.stringify(value, null, 2) ?? "—";
  const hasToken = /"(?:\\.|[^"\\])*"|\b(?:true|false|null)\b|-?\b\d+(?:\.\d+)?(?:[Ee][+-]?\d+)?\b/g;
  return <pre className="nx-json" tabIndex={0}>{source.split("\n").map((line, index) => {
    let position = 0;
    const pieces = [];
    for (const match of line.matchAll(hasToken)) {
      const start = match.index;
      const token = match[0];
      if (start > position) pieces.push(line.slice(position, start));
      position = start + token.length;
      const type = token[0] !== '"' ? "scalar" : /^\s*:/.test(line.slice(position)) ? "key" : "value";
      pieces.push(<span className={`nx-code-${type}`} key={start}>{token}</span>);
    }
    return <span className="nx-code-line" key={index}>{pieces}{line.slice(position)}{"\n"}</span>;
  })}</pre>;
}

export function Events({ rows, select, selected }: { rows: EventRow[]; select?: (row: EventRow) => void; selected?: number }) {
  if (!rows.length) return <div className="nx-quiet"><LuRadio /> Awaiting incident events</div>;
  return <div className="nx-event-list">{rows.map(row => {
    const content = <>
      <span className="nx-event-icon">{["recovered", "record_issued", "memory_admitted", "baseline"].includes(row.kind) ?
        <LuCircleCheck /> : ["anomaly", "execution_failed"].includes(row.kind) ? <LuTriangleAlert /> : <LuRadio />}</span>
      <span><strong>{row.detail.summary}</strong><small>{pretty(row.kind)}</small></span>
      <time>{formatTime(row.at)}</time>
    </>;
    return select ? <button type="button" key={row.sequence} aria-current={selected === row.sequence}
      className="nx-event" onClick={() => select(row)}>{content}</button> : <div className="nx-event" key={row.sequence}>{content}</div>;
  })}</div>;
}

export function Sparkline({ values, tone = "cyan", fill = false }: { values: number[]; tone?: string; fill?: boolean }) {
  const id = useId();
  if (values.length < 2) return <div className="nx-spark-wait" aria-hidden="true" />;
  const min = Math.min(0, ...values);
  const span = Math.max(...values) - min || 1;
  const coordinates = values.map((value, index) => [4 + index / (values.length - 1) * 172, 42 - (value - min) / span * 34]);
  const path = coordinates.map(([x, y], index) => `${index ? "L" : "M"}${x},${y}`).join(" ");
  const last = coordinates[coordinates.length - 1];
  return <svg viewBox="0 0 180 46" preserveAspectRatio="none" className={`nx-spark chart-${tone}`} aria-hidden="true">
    <defs><linearGradient id={id} x1="0" y1="0" x2="0" y2="1"><stop stopColor="currentColor" stopOpacity=".22" /><stop offset="1" stopColor="currentColor" stopOpacity="0" /></linearGradient></defs>
    {fill && <path d={`${path} L176,46 L4,46 Z`} fill={`url(#${id})`} />}
    <path d={path} fill="none" stroke="currentColor" vectorEffect="non-scaling-stroke" strokeWidth="1.6" />
    <circle cx={last[0]} cy={last[1]} r="2" fill="currentColor" />
  </svg>;
}

export function functionalChecks(sample: Sample): (readonly [string, boolean])[] {
  const checks: (readonly [string, boolean])[] = [
    ["SQLite write and read", sample.sqlite.primary_ok],
    ["Primary data sentinel", sample.sqlite.primary_sentinel_ok],
    ["Independent DB control", sample.sqlite.control_ok],
    ["Direct HTTP content", sample.http.delivery_ok],
    ["Routed HTTP content", sample.http.gateway_ok],
    ["Independent HTTP control", sample.http.control_ok],
  ];
  if (sample.kubernetes) checks.push(["Kubernetes pods ready and serving", sample.kubernetes.ok]);
  return checks;
}

export function Oracle({ sample }: { sample?: Sample | null }) {
  if (!sample) return <div className="nx-muted">Waiting for functional results</div>;
  return <ul className="nx-oracle">{functionalChecks(sample).map(([label, ok]) => <li key={label}>
    {ok ? <LuCircleCheck className="nx-green" /> : <LuTriangleAlert className="nx-red" />}
    <span>{label}</span><span className={ok ? "nx-green" : "nx-red"}>{ok ? "Passed" : "Failed"}</span>
  </li>)}</ul>;
}

export function NextAction({ children, onClick, disabled }: { children: ReactNode; onClick: () => void; disabled?: boolean }) {
  return <button className="nx-button nx-primary" type="button" disabled={disabled} onClick={onClick}>{children}<LuArrowRight /></button>;
}

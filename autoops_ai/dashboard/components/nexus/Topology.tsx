"use client";

import { PointerEvent, useEffect, useRef, useState } from "react";
import { LuActivity, LuBox, LuBoxes, LuDatabase, LuFocus, LuMaximize, LuMinus, LuPlus, LuRoute, LuSearch, LuShieldCheck } from "react-icons/lu";
import { Badge, PanelTitle, ms } from "./ui";
import type { Sample, State } from "./types";

type Point = [number, number];
type Frame = { width: number; height: number };
const defaultFrame = { width: 760, height: 270 };
const center = { zoom: 1, x: 0, y: 0 };

function mapLayout({ width, height }: Frame, portrait: boolean) {
  const gutter = width < 560 ? 20 : 26;
  const nodeWidth = portrait ? Math.min(168, (width - 58) / 2) : Math.min(185, (width - 2 * gutter - 62) / 3);
  const left = gutter + nodeWidth / 2;
  const right = width - left;
  const middle = width / 2;
  const top = portrait ? 37 : 41;
  const positions: Record<string, Point> = portrait ? {
    monitor: [middle, top], gateway: [left, height * .37], sqlite: [right, height * .37],
    delivery: [left, height * .63], http_control: [left, height - 38], db_control: [right, height * .78],
    k8s_orders: [right, height * .57],
  } : {
    monitor: [left, height * .48], gateway: [middle, height * .29], sqlite: [middle, height * .72],
    delivery: [right, top], http_control: [right, height * .46], db_control: [right, height * .76],
    k8s_orders: [left, height * .86],
  };
  return { nodeWidth, positions };
}

function connect(from: string, to: string, positions: Record<string, Point>, frame: Frame, nodeWidth: number, portrait: boolean) {
  const [x, y] = positions[from];
  const [end, targetY] = positions[to];
  const half = nodeWidth / 2;
  if (to === "k8s_orders" && !portrait) {
    // Directly below the probe runner in the left column.
    return { path: `M${x},${y + 27} V${targetY - 27}`, port: [end, targetY - 27] };
  }
  if (to === "db_control" || to === "k8s_orders") {
    const rail = portrait ? frame.width - 8 : frame.height - 12;
    const path = portrait
      ? `M${x + half},${y} H${rail - 10} Q${rail},${y} ${rail},${y + 10} V${targetY - 10} Q${rail},${targetY} ${rail - 10},${targetY} H${end + half}`
      : `M${x},${y + 28} V${rail - 14} Q${x},${rail} ${x + 14},${rail} H${end - 14} Q${end},${rail} ${end},${rail - 14} V${targetY + 27}`;
    return { path, port: portrait ? [end + half, targetY] : [end, targetY + 27] };
  }
  if (portrait && to === "http_control") {
    const path = `M${x - half},${y} H18 Q7,${y} 7,${y + 11} V${targetY - 11} Q7,${targetY} 18,${targetY} H${end - half}`;
    return { path, port: [end - half, targetY] };
  }
  if (portrait) {
    const start = y + 27;
    const finish = targetY - 27;
    const bend = (start + finish) / 2;
    return { path: `M${x},${start} C${x},${bend} ${end},${bend} ${end},${finish}`, port: [end, finish] };
  }
  const start = x + half;
  const finish = end - half;
  const bend = (start + finish) / 2;
  return { path: `M${start},${y} C${bend},${y} ${bend},${targetY} ${finish},${targetY}`, port: [finish, targetY] };
}

const icons = { monitor: LuActivity, gateway: LuRoute, delivery: LuBox,
  http_control: LuShieldCheck, sqlite: LuDatabase, db_control: LuDatabase, k8s_orders: LuBoxes };

export default function Topology({ state, sample = state.sample, replay = false, focusService = "", compact = false }: {
  state: State; sample?: Sample; replay?: boolean; focusService?: string; compact?: boolean;
}) {
  const [selected, setSelected] = useState<string | null>(null);
  const [filter, setFilter] = useState("");
  const [camera, setCamera] = useState(center);
  const { zoom, x: panX, y: panY } = camera;
  const [focus, setFocus] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const graph = useRef<HTMLDivElement>(null);
  const container = useRef<HTMLElement>(null);
  const [frame, setFrame] = useState(defaultFrame);
  const portrait = frame.width < 550;
  const { width: viewWidth, height: viewHeight } = frame;
  const { positions, nodeWidth } = mapLayout(frame, portrait);

  useEffect(() => {
    const target = graph.current;
    if (!target) return;
    let prior = defaultFrame;
    const observer = new ResizeObserver(([entry]) => {
      const measured = { width: Math.min(1260, Math.round(entry.contentRect.width)), height: Math.round(entry.contentRect.height) };
      if (!measured.width || !measured.height || (prior.width === measured.width && prior.height === measured.height)) return;
      prior = measured;
      setFrame(measured);
      setCamera(center);
    });
    observer.observe(target);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    if (focusService) {
      setSelected(focusService);
      setFocus(false);
      setFilter("");
      graph.current?.scrollIntoView({ block: "nearest" });
    }
  }, [focusService]);
  useEffect(() => {
    if (!expanded) return;
    function escape(event: KeyboardEvent) {
      if (event.key === "Escape") setExpanded(false);
    }
    document.addEventListener("keydown", escape);
    return () => document.removeEventListener("keydown", escape);
  }, [expanded]);
  const dragging = useRef<{ x: number; y: number; startX: number; startY: number } | null>(null);
  const upstream = state.edges.filter(([, end]) => end === selected).map(([start]) => start);
  const downstream = state.edges.filter(([start]) => start === selected).map(([, end]) => end);
  const inspected = state.services.find(service => service.id === selected);
  const visible = new Set(state.services.filter(service => !filter || `${service.name} ${service.kind}`.toLowerCase().includes(filter.toLowerCase()))
    .filter(service => !focus || [selected, ...upstream, ...downstream].includes(service.id)).map(service => service.id));
  const healthy = state.services.filter(service => sample?.services[service.id]?.ok).length;

  function begin(event: PointerEvent<HTMLDivElement>) {
    if ((event.target as HTMLElement).closest("button")) return;
    dragging.current = { x: event.clientX, y: event.clientY, startX: panX, startY: panY };
    event.currentTarget.setPointerCapture(event.pointerId);
  }
  function move(event: PointerEvent<HTMLDivElement>) {
    const origin = dragging.current;
    if (!origin) return;
    setCamera(current => ({ ...current, x: origin.startX + event.clientX - origin.x, y: origin.startY + event.clientY - origin.y }));
  }
  function fit() {
    setCamera(center);
  }
  async function fullscreen() {
    if (expanded) {
      setExpanded(false);
    } else if (document.fullscreenElement === container.current) {
      await document.exitFullscreen();
    } else if (document.fullscreenElement || !container.current?.requestFullscreen) {
      setExpanded(true);
    } else {
      await container.current.requestFullscreen().catch(() => setExpanded(true));
    }
  }
  return <section className={`nx-panel nx-topology ${compact ? "nx-topology-compact" : ""} ${expanded ? "nx-topology-expanded" : ""}`} ref={container}>
    <PanelTitle title="Service Topology" icon={<LuRoute />}>
      <Badge dot tone={replay ? "amber" : "green"}>{replay ? "Recorded" : "Live probes"}</Badge>
      <button aria-label="Fullscreen topology" title="Fullscreen topology" className="nx-icon-button" onClick={fullscreen}><LuMaximize /></button>
    </PanelTitle>
    <div className="nx-graph-toolbar">
      <label><LuSearch /><input aria-label="Filter services" placeholder="Filter services…" value={filter} onChange={event => setFilter(event.target.value)} /></label>
      <div><span>{visible.size} {visible.size === 1 ? "service" : "services"}</span>
        <button className="nx-icon-button" aria-label="Zoom out" title="Zoom out" onClick={() => setCamera(value => ({ ...value, zoom: Math.max(.65, value.zoom - .15) }))}><LuMinus /></button>
        <button className="nx-icon-button" aria-label="Zoom in" title="Zoom in" onClick={() => setCamera(value => ({ ...value, zoom: Math.min(2, value.zoom + .15) }))}><LuPlus /></button>
        <button className="nx-icon-button" aria-label="Reset graph view" title="Fit and centre the topology" onClick={fit}><LuFocus /></button>
      {!portrait && <button className="nx-minimap" aria-label="Fit topology to view" title="Topology overview · fit to view" onClick={fit}>
        <svg viewBox={`0 0 ${viewWidth} ${viewHeight}`} aria-hidden="true">
          {state.edges.filter(([source, target]) => positions[source] && positions[target]).map(([source, target]) => <line key={`${source}-${target}`} x1={positions[source][0]} y1={positions[source][1]}
            x2={positions[target][0]} y2={positions[target][1]} />)}
          {state.services.filter(item => positions[item.id]).map(item => <rect key={item.id} x={positions[item.id][0] - 32} y={positions[item.id][1] - 17}
            width="64" height="34" rx="8" className={sample.services[item.id]?.ok ? "chart-green" : "chart-red"} />)}
          <rect className="nx-minimap-window" x={viewWidth * (1 - 1 / zoom) / 2 - panX / zoom} y={viewHeight * (1 - 1 / zoom) / 2 - panY / zoom}
            width={viewWidth / zoom} height={viewHeight / zoom} rx="12" />
        </svg>
        <span>{Math.round(zoom * 100)}%</span>
      </button>}</div>
    </div>
    <div className={`nx-graph ${portrait ? "is-portrait" : ""}`} ref={graph} onPointerDown={begin} onPointerMove={move} onPointerUp={() => dragging.current = null} onPointerCancel={() => dragging.current = null}>
      <div className="nx-graph-transform" style={{ transform: `translate(${panX}px,${panY}px) scale(${zoom})` }}>
        <div className="nx-graph-space">
          <svg className="nx-edges" viewBox={`0 0 ${viewWidth} ${viewHeight}`} preserveAspectRatio="none" aria-hidden="true">
            {state.edges.map(([from, to]) => {
              if (!positions[from] || !positions[to]) return null;
              const { path, port } = connect(from, to, positions, frame, nodeWidth, portrait);
              const healthyEdge = sample?.services[to]?.ok && (from !== "gateway" || to !== "delivery" || sample.services.gateway?.ok);
              const related = from === selected || to === selected;
              return <g className={`nx-edge ${healthyEdge ? "edge-up" : "edge-down"} ${related ? "edge-related" : ""} ${visible.has(from) && visible.has(to) ? "" : "edge-muted"}`} key={`${from}-${to}`}>
                <path d={path} />{!replay && <path className="nx-edge-signal" d={path} key={String(healthyEdge)} />}<circle cx={port[0]} cy={port[1]} r="2.5" />
              </g>;
            })}
          </svg>
          {state.services.map(service => {
            if (!positions[service.id]) return null;
            const [x, y] = positions[service.id];
            const Icon = icons[service.id as keyof typeof icons] ?? LuBox;
            const health = sample?.services[service.id];
            return <button key={service.id} type="button" title={service.name} tabIndex={visible.has(service.id) ? 0 : -1} aria-pressed={selected === service.id}
              className={`nx-node ${health?.ok ? "node-up" : health ? "node-down" : "node-unknown"} ${visible.has(service.id) ? "" : "node-muted"} ${upstream.includes(service.id) || downstream.includes(service.id) ? "node-related" : ""}`}
              style={{ left: `${x / viewWidth * 100}%`, top: `${y / viewHeight * 100}%`, width: nodeWidth }}
              onClick={() => { setSelected(selected === service.id ? null : service.id); setFocus(false); }}>
              <span className="nx-node-icon"><Icon /></span><span className="nx-node-text"><strong>{service.name}</strong><small>{health?.ms != null ? `${ms(health.ms)} · ${health.ok ? "Healthy" : "Failed"}` : health ? (health.ok ? "Healthy" : "Failed") : "Unknown"}</small></span><span className="nx-node-dot" key={String(health?.ok)} />
            </button>;
          })}
        </div>
      </div>
      {!visible.size && <div className="nx-graph-no-results">No services match your filter</div>}

    </div>
    {inspected ? <div className="nx-node-inspector">
      <div><strong>{inspected.name}</strong><span>{sample.services[inspected.id]?.ok ? "Observed healthy" : sample.services[inspected.id] ? "Observed check failed" : "No observation"} · {ms(sample.services[inspected.id]?.ms)}</span></div>
      <div className="nx-dependency-links">{[...upstream, ...downstream].map(id => <button className="nx-inline" key={id} onClick={() => setSelected(id)} title={upstream.includes(id) ? "Upstream" : "Downstream"}>{state.services.find(item => item.id === id)?.name}</button>)}</div>
      <button className="nx-button nx-small" onClick={() => setFocus(!focus)}>{focus ? "Show topology" : "Focus dependencies"}</button>
    </div> : <div className="nx-graph-footer"><span><i className="nx-dot green" /> Observed healthy</span><span><i className="nx-dot red" /> Observed failure</span><span className="nx-graph-count">{healthy} / {state.services.length} healthy</span></div>}
  </section>;
}

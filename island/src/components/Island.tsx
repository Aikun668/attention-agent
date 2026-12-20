import type { ReactNode } from "react";
import { Card } from "./Card";
import { Capsule, Chevron } from "./Capsule";
import { Mascot } from "./Mascot";
import { companionCenter, listHeight, outline, ramp, showsList, type IslandMode, type Pose } from "../lib/geometry";
import type { LineRow, TodayData } from "../lib/types";
import { Today } from "./Today";

type Props = {
  mode: IslandMode; frame: Pose; warning: boolean; settled: boolean; lines: LineRow[];
  running: number; connected: boolean; onToggle: () => void; children?: ReactNode;
  today: TodayData | null | undefined; onToday: () => void;
};

export function Island({ mode, frame, warning, settled, lines, running, connected, onToggle, children, today, onToday }: Props) {
  const { width, height, top, path, dock, open } = outline(frame);
  const expanded = showsList(mode);
  const list = listHeight(lines.length, mode === "today");
  const headerHeight = 34 + 10 * dock + 2 * open;
  const center = companionCenter(frame);
  return <section className="island" data-state={mode} data-settled={settled}
    data-warning={warning} style={{ width, height, top }} aria-label="注意力灵动岛">
    <svg className="skin" aria-hidden="true">
      <defs>
        <linearGradient id="fill" x1="0" y1="0" x2="1" y2="0.5">
          <stop stopColor="#1e1e33"/><stop offset="0.56" stopColor="#1b1b2e"/>
          <stop offset="1" stopColor="#1c1d31"/>
        </linearGradient>
        <linearGradient id="rim" x1="0" y1="0" x2="0" y2="1">
          <stop stopColor="#bcaaff"/><stop offset="0.65" stopColor="#c895ff"/>
          <stop offset="1" stopColor="#b784f3"/>
        </linearGradient>
        <linearGradient id="warm" x1="0" y1="0" x2="1" y2="0.5">
          <stop stopColor="#ffad64"/><stop offset="0.52" stopColor="#ffd198"/>
          <stop offset="1" stopColor="#ff844c"/>
        </linearGradient>
        <path id="shape" d={path} />
      </defs>
      <use href="#shape" fill="url(#fill)" />
      <use href="#shape" fill="none" stroke="#9b75dd" strokeWidth="4" opacity=".19"/>
      <use href="#shape" fill="none" stroke="url(#rim)" strokeWidth="1.5"/>
      <g className="heat">
        <use href="#shape" className="breath" fill="none" stroke="#ff9038" strokeWidth="7" />
        <use href="#shape" fill="#fd8623" fillOpacity=".045" stroke="#ff8639" strokeWidth="4" strokeOpacity=".24"/>
        <use href="#shape" fill="none" stroke="url(#warm)" strokeWidth="1.6"/>
      </g>
      <use href="#shape" className="focus" fill="none" stroke="#fff" strokeWidth="1.3"/>
    </svg>

    <button type="button" className="summary" onClick={onToggle} style={{ height: headerHeight }}
      aria-label={expanded ? "收起灵动岛" : "展开执行中的任务"} aria-expanded={expanded}>
      <span className="companion" style={{ left: `calc(50% + ${center}px - var(--icon-size) / 2)` }}>
        <Mascot />
      </span>
      {(!expanded || !settled) && <Capsule connected={connected} running={running} dock={dock} open={open} />}
      <Chevron dock={dock} open={open} detail={frame.detail} />
    </button>
    {(expanded || open > 0) && <div className="details" inert={!expanded}
      style={{ clipPath: `path("${path}")` }}>
      <div className="divider" style={{ transform: `scaleX(${ramp(open, 0.18, 0.8)})` }} />
      <Card lines={lines} connected={connected} open={open} height={height} listHeight={list} />
      <Today data={today} connected={connected} onToggle={onToday} expanded={mode === "today"}
        top={37 + list} height={height} detail={frame.detail} />
    </div>}
    {children && <div className="speech-anchor" style={{ left: `calc(50% + ${center}px)` }}>
      {children}
    </div>}
  </section>;
}

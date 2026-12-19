import type { CSSProperties } from "react";
import { Capsule } from "./Capsule";
import { Card } from "./Card";
import { geometry, type IslandMode } from "../lib/geometry";
import type { LineRow } from "../lib/types";

const notch = "M0 0 C15 0 26 9 31 24 C35 36 42 43.27 52 43.27 H232 C242 43.27 249 36 253 24 C258 9 269 0 284 0";

export function Island({ mode, lines, running, connected, onChange }: {
  mode: IslandMode; lines: LineRow[]; running: number; connected: boolean;
  onChange: (mode: IslandMode) => void;
}) {
  const { width, height } = geometry(mode, lines.length);
  const attached = mode === "attached";
  const style = { "--panel-width": `${width}px`, "--panel-height": `${height}px` } as CSSProperties;
  return (
    <section className={`island island--${mode}`} data-state={mode} style={style} aria-label="注意力灵动岛">
      {attached && <svg className="notch" viewBox="0 0 284 44" preserveAspectRatio="none" aria-hidden="true">
        <defs>
          <linearGradient id="rim" x1="0" x2="0" y1="0" y2="1" gradientUnits="objectBoundingBox">
            <stop stopColor="#b5a2f5"/><stop offset="0.65" stopColor="#c895ff"/><stop offset="1" stopColor="#b784f3"/>
          </linearGradient>
        </defs>
        <path d={notch + "Z"} fill="#1b1b2f"/>
        <path d={notch} fill="none" stroke="#51416c" strokeWidth="2.5"/>
        <path d={notch} fill="none" stroke="url(#rim)" strokeWidth="1.45"/>
      </svg>}
      {mode === "expanded"
        ? <Card lines={lines} connected={connected} onClose={() => onChange("capsule")} />
        : <Capsule attached={attached} running={running} connected={connected}
            onClick={() => onChange(attached ? "capsule" : "expanded")} />}
    </section>
  );
}

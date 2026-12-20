import { memo } from "react";
import type { TimeRange, TodayData, Visit } from "../lib/types";

const palette = ["#667ff4", "#41cba2", "#ee82b0", "#ffb654", "#aa8aef", "#49bede",
  "#f37d6b", "#b5d370", "#e2a1fa", "#5bdacc", "#d29a71", "#879cce"];

export function ink(data: TodayData, label: number) {
  const slot = data.slots[label];
  return palette[slot] ?? "hsl(" + (slot * 137.51) % 360 + " 64% 67%)";
}

const beijingClock = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Asia/Shanghai", hourCycle: "h23", hour: "2-digit", minute: "2-digit",
});
const beijingClockWithSeconds = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Asia/Shanghai", hourCycle: "h23", hour: "2-digit", minute: "2-digit", second: "2-digit",
});

export function clock(t: number, seconds = false) {
  return (seconds ? beijingClockWithSeconds : beijingClock).format(t);
}

export function span(start: number, end: number, seconds = false) {
  const fine = seconds || clock(start) === clock(end);
  return clock(start, fine) + "–" + clock(end, fine);
}

export function duration(ms: number) {
  const total = Math.floor(ms / 1000);
  const h = Math.floor(total / 3600), m = Math.floor(total / 60) % 60, s = total % 60;
  if (!total) return "不足 1 秒";
  return (h ? h + "时" : "") + (m ? m + "分" : "") + (s ? s + "秒" : "");
}

export function fraction({ start, end }: TimeRange, t: number) {
  return Math.min(1, Math.max(0, (t - start) / Math.max(end - start, 1)));
}

export function clipVisits(visits: Visit[], range: TimeRange): Visit[] {
  const result: Visit[] = [];
  for (const [a, b, label] of visits) {
    if (a >= range.end) break;
    if (b > range.start) result.push([Math.max(a, range.start), Math.min(b, range.end), label]);
  }
  return result;
}

type RibbonProps = {
  data: TodayData; range: TimeRange; visits: Visit[];
  mini?: boolean; highlight?: number; marked?: Visit;
};

export const Ribbon = memo(function Ribbon({ data, range, visits, mini, highlight, marked }: RibbonProps) {
  return <svg className={mini ? "ribbon mini" : "ribbon"} role="img"
      data-highlighting={highlight != null}
      aria-label={visits.length ? "对话停留时间轴" : "暂无对话停留"}>
    {visits.map(([a, b, label]) => {
      const x = fraction(range, a), width = fraction(range, b) - x;
      const active = highlight == null || highlight === data.slots[label];
      return <rect key={a + "-" + label} x={x * 100 + "%"} width={width * 100 + "%"}
        height="100%" fill={ink(data, label)} opacity={active ? 1 : .2} data-label={label}
        stroke={marked?.[0] === a ? "#fff" : highlight != null && active && width < .006
          ? ink(data, label) : "none"} strokeWidth={2} />;
    })}
  </svg>;
});

export const TimeAxis = memo(function TimeAxis({ range, step }: { range: TimeRange; step: number }) {
  const { start, end } = range;
  const duration = end - start;
  const interval = step * Math.max(1, Math.ceil(duration / (4 * step)));
  const ticks = [start];
  for (let t = start + interval; t < end - duration * .16; t += interval) ticks.push(t);
  const seconds = duration < 60_000;
  if (clock(start, seconds) !== clock(end, seconds)) ticks.push(end);
  return <div className="time-axis" aria-hidden="true">
    {ticks.map(t => <span key={t} style={{ left: 100 * fraction(range, t) + "%" }}>{clock(t, seconds)}</span>)}
  </div>;
});

// The main ribbon and plot share the same time scale. A partial last quarter
// keeps its real width, with a dashed edge to distinguish it from a closed bin.
export function Bands({ range, selected, current, pinned }: {
  range: TimeRange; selected?: TimeRange; current?: TimeRange; pinned: boolean;
}) {
  const style = (v: TimeRange) => ({
    left: 100 * fraction(range, v.start) + "%",
    width: 100 * (fraction(range, v.end) - fraction(range, v.start)) + "%",
  });
  return <>
    {current && <i className="live-band" style={style(current)} />}
    {selected && <i className={"focus-band" + (pinned ? " pinned" : "")} style={style(selected)} />}
  </>;
}

export const ActivityPlot = memo(function ActivityPlot({ data, range }: { data: TodayData; range: TimeRange }) {
  const { step } = data;
  const offset = Math.round((range.start - data.start) / step);
  const bins = data.bins.slice(offset, Math.ceil((range.end - data.start) / step));
  const hasOther = bins.some(b => b.other > 0);
  const maximum = Math.max(2, ...bins.map(b => Math.max(b.peak, b.running + b.complete + b.other)));
  const tick = Math.ceil(maximum / 4), top = Math.ceil(maximum / tick) * tick;
  const width = 320, height = 70;
  const x = (i: number) => width * fraction(range, range.start + i * step);
  const y = (n: number) => height * (1 - n / top);
  const line = bins.map((b, i) => (i ? "V" : "M0 ") + y(b.peak) + "H" + x(i + 1)).join("");
  return <>
    <div className="chart-key series">
      <span title="每 15 分钟同时执行的对话数峰值"><i className="line-sample" />并行峰值</span>
      <span><i className="bar-sample complete" />切到已完成</span>
      <span><i className="bar-sample running" />切到执行中</span>
      {hasOther && <span title="中断、超时或无法确认状态的切换"><i className="bar-sample other" />其他</span>}
    </div>
    <svg className="plot" viewBox="0 -2 320 74" preserveAspectRatio="none" aria-hidden="true">
      {Array.from({ length: top / tick + 1 }, (_, i) => i * tick).map(n =>
        <g key={n}>
          <line x2={width} y1={y(n)} y2={y(n)} stroke="#59586d" strokeDasharray={n ? "3 2" : "none"} strokeWidth=".7" />
          <text x="-6" y={y(n) + 3.5} textAnchor="end" fontSize={top >= 100 ? 9 : 10} fill="#e8e7ef">{n}</text>
        </g>)}
      {bins.map((b, i) => {
        const a = x(i), w = x(i + 1) - a, bw = Math.min(16, w * .74);
        return <g key={i}>
          {(["complete", "running", "other"] as const).map(k => {
            if (!b[k]) return null;
            const base = k === "complete" ? 0 : b.complete + (k === "other" ? b.running : 0);
            return <rect key={k} className={k} x={a + (w-bw)/2} width={bw}
              y={y(base + b[k])} height={y(base) - y(base + b[k])} rx={Math.min(1, bw/4)} />;
          })}
        </g>;
      })}
      <path d={line} fill="none" stroke="#fff" strokeWidth="1.65" strokeLinejoin="round" />
    </svg>
  </>;
});

import { CARD_WIDTH, TODAY_WIDTH, ramp } from "../lib/geometry";

export function ChevronMark({ shape }: { shape: number }) {
  return <path d={`M2 ${7 - shape * 4} L10 ${7 + shape * 4} L18 ${7 - shape * 4}`} />;
}

export function Chevron({ dock, open, detail }: { dock: number; open: number; detail: number }) {
  const size = 9 + open * 4;
  const shape = 1 - 2 * ramp(open, 0.08, 0.74);
  const offset = 84 + dock * 4 + open * 40 + detail * (TODAY_WIDTH - CARD_WIDTH) / 2;
  return <svg className="chevron" viewBox="0 0 20 14" aria-hidden="true"
    style={{ width: size, height: size * 0.78, left: `calc(50% + ${offset - size / 2}px)`,
      opacity: ramp(dock, 0.12, 0.94) + ramp(open, 0.36, 0.91) }}>
    <ChevronMark shape={shape} />
  </svg>;
}

type Props = { dock: number; open: number; running: number; connected: boolean };
export function Capsule({ dock, open, running, connected }: Props) {
  // A 16px tabular digit takes about 9px. Keep the capsule's right edge
  // fixed, and share the extra width between both gaps when docked.
  const extraWidth = (String(running).length - 1) * 9;
  const left = -16 - dock * 18 - extraWidth * (1 - dock / 2);
  const divider = 33 + dock * 12 + extraWidth / 2;
  const opacity = 1 - ramp(open, 0.015, 0.47);
  return <>
    <span className="rule" aria-hidden="true"
      style={{ left: `calc(50% - ${divider}px)`, opacity: (1 - dock) * opacity }} />
    <span className="summary-copy" role="status"
      style={{ opacity, left: `calc(50% + ${left}px)`, transform: `translateY(${-4 * open}px)` }}>
      {connected ? <><strong key={running}>{running}</strong><span>个任务执行中</span></> : "未连接"}
    </span>
  </>;
}

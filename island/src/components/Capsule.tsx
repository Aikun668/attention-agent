import { Mascot } from "./Mascot";

export function Chevron({ up = false }: { up?: boolean }) {
  return (
    <svg className="chevron" viewBox="0 0 20 14" aria-hidden="true">
      <path d={up ? "m2 11 8-8 8 8" : "m2 3 8 8 8-8"} />
    </svg>
  );
}

type Props = { attached: boolean; running: number; connected: boolean; onClick: () => void };
export function Capsule({ attached, running, connected, onClick }: Props) {
  return (
    <button type="button" className="summary" data-wide-count={running >= 10} onClick={onClick}
      aria-label={attached ? "悬浮显示灵动岛" : "展开执行中的任务"} aria-expanded={false}>
      <Mascot />
      {!attached && <span className="rule" aria-hidden="true" />}
      <span className="summary-copy" role="status">
        {connected ? <><strong>{running}</strong><span>个任务执行中</span></> : "未连接"}
      </span>
      {attached && <Chevron />}
    </button>
  );
}

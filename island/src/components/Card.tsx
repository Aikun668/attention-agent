import type { LineRow } from "../lib/types";
import { ramp } from "../lib/geometry";
import claudeIcon from "../assets/claude-tile.png";
import codexIcon from "../assets/codex-tile.png";

function ToolIcon({ tool }: { tool: string | null }) {
  const source = tool === "claude" ? claudeIcon : tool === "codex" ? codexIcon : undefined;
  return source ? <img className="tool-icon" alt={tool ?? ""} src={source} /> :
    <span className="tool-icon tool-other" aria-hidden="true">···</span>;
}

type Props = { lines: LineRow[]; connected: boolean; open: number; height: number; listHeight: number };
export function Card({ lines, connected, open, height, listHeight }: Props) {
  const visible = listHeight / 42;
  return (
    <div className="card-list" role="list" aria-label="执行中的任务"
      style={{ maxHeight: listHeight }} tabIndex={lines.length > visible ? 0 : undefined}>
      {(!connected || !lines.length) &&
        <div className="card-empty" style={{ opacity: ramp(open, 0.28, 0.74) }}>
          {connected ? "暂无执行中的任务" : "未连接"}
        </div>}
      {connected && lines.map((line, i) => {
        const label = line.label || line.session_id.slice(0, 8);
        // Keep the row inside the moving rim even on a fast reversal.
        const row = Math.min(i, visible - 1);
        const bottom = 37 + 42 * (row + 1);
        const reveal = ramp(open, 0.31 + row * 0.08, 0.72 + row * 0.061) *
          ramp(height, bottom - 13, bottom + 7);
        return <div className="card-row" role="listitem" key={line.session_id}
          style={{ opacity: reveal, transform: `translateY(${(1 - reveal) * -7}px)` }}>
          <ToolIcon tool={line.tool} />
          <span className="rule" aria-hidden="true" />
          <span className="session-name" title={label}>{label}</span>
          <span className="tag"><i aria-hidden="true" />执行中</span>
        </div>;
      })}
    </div>
  );
}

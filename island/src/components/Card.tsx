import type { LineRow } from "../lib/types";
import { Mascot } from "./Mascot";
import { Chevron } from "./Capsule";
import claudeIcon from "../assets/claude-tile.png";
import codexIcon from "../assets/codex-tile.png";

function ToolIcon({ tool }: { tool: string | null }) {
  const source = tool === "claude" ? claudeIcon : tool === "codex" ? codexIcon : undefined;
  return source ? <img className="tool-icon" alt={tool ?? ""} src={source} /> :
    <span className="tool-icon tool-other" aria-hidden="true">···</span>;
}

type Props = { lines: LineRow[]; connected: boolean; onClose: () => void };
export function Card({ lines, connected, onClose }: Props) {
  return (
    <>
      <button type="button" className="card-heading" onClick={onClose}
        title="收起灵动岛" aria-label="收起灵动岛" aria-expanded="true">
        <Mascot /><Chevron up />
      </button>
      <div className="card-list" role="list" aria-label="执行中的任务" tabIndex={lines.length > 5 ? 0 : undefined}>
        {(!connected || !lines.length) && <div className="card-empty">{connected ? "暂无执行中的任务" : "未连接"}</div>}
        {connected && lines.map(line => {
          const label = line.label || line.session_id.slice(0, 8);
          return <div className="card-row" role="listitem" key={line.session_id}>
            <ToolIcon tool={line.tool} />
            <span className="rule" aria-hidden="true" />
            <span className="session-name" title={label}>{label}</span>
            <span className="tag"><i aria-hidden="true" />执行中</span>
          </div>;
        })}
      </div>
    </>
  );
}

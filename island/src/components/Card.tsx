import { motion } from "motion/react";
import type { LineRow } from "../lib/types";
import { Mascot } from "./Mascot";

type Props = {
  running: number;
  lines: LineRow[];
  connected: boolean;
  onClose: () => void;
};

function rowLabel(line: LineRow): string {
  return line.label ?? line.session_id.slice(0, 8);
}

/** Expanded card: header + the live list of conversations. Click anywhere to collapse. */
export function Card({ running, lines, connected, onClose }: Props) {
  const headline = connected ? `${running} 个对话执行中` : "未连接";
  return (
    <motion.div className="card" layout onClick={onClose}>
      <div className="card-header">
        <Mascot busy={connected && running > 0} size={22} />
        <span className="card-headline">{headline}</span>
      </div>
      <div className="card-list">
        {lines.length === 0 && <div className="card-empty">暂无对话</div>}
        {lines.map((line) => (
          <div className="card-row" key={line.session_id}>
            <span className="card-label">{rowLabel(line)}</span>
            {line.running && <span className="tag">执行中</span>}
          </div>
        ))}
      </div>
    </motion.div>
  );
}

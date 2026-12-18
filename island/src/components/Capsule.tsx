import { motion } from "motion/react";
import { Mascot } from "./Mascot";

type Props = {
  running: number;
  connected: boolean;
  onClick: () => void;
};

/** Collapsed pill: mascot + a running-count badge once something is active. */
export function Capsule({ running, connected, onClick }: Props) {
  const busy = connected && running > 0;
  return (
    <motion.button
      type="button"
      className="capsule"
      layout
      onClick={onClick}
      whileTap={{ scale: 0.94 }}
      data-connected={connected}
    >
      <Mascot busy={busy} />
      {busy && (
        <motion.span className="badge" layout initial={{ scale: 0 }} animate={{ scale: 1 }}>
          {running}
        </motion.span>
      )}
      {!connected && <span className="dot-offline" />}
    </motion.button>
  );
}

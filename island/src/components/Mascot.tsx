import { motion } from "motion/react";

interface MascotProps {
  busy: boolean;
  size?: number;
}

const BODY_VARIANTS = {
  idle: {
    scale: [1, 1.06, 1],
    rotate: 0,
    transition: { duration: 2.6, repeat: Infinity, ease: "easeInOut" as const },
  },
  busy: {
    scale: [1, 1.1, 0.96, 1],
    rotate: [0, -4, 4, 0],
    transition: { duration: 1.1, repeat: Infinity, ease: "easeInOut" as const },
  },
};

/** An original rounded mascot — not a copy of any third-party character art — that
 * breathes gently at idle and perks up (faster pulse + a little orbiting spark) while busy. */
export function Mascot({ busy, size = 26 }: MascotProps) {
  return (
    <svg width={size} height={size} viewBox="0 0 28 28" style={{ overflow: "visible" }}>
      <motion.g
        animate={busy ? "busy" : "idle"}
        variants={BODY_VARIANTS}
        style={{ transformOrigin: "14px 14px" }}
      >
        <rect x={3} y={3} width={22} height={22} rx={9} fill="#ff8a3d" />
        <circle cx={10.5} cy={13} r={1.6} fill="#2a1400" />
        <circle cx={17.5} cy={13} r={1.6} fill="#2a1400" />
        <motion.path
          d={busy ? "M10 18 Q14 22 18 18" : "M10.5 17.5 Q14 19.5 17.5 17.5"}
          stroke="#2a1400"
          strokeWidth={1.6}
          strokeLinecap="round"
          fill="none"
          animate={{ d: busy ? "M10 18 Q14 22 18 18" : "M10.5 17.5 Q14 19.5 17.5 17.5" }}
          transition={{ duration: 0.3 }}
        />
      </motion.g>
      {busy && (
        <motion.circle
          cx={23}
          cy={6}
          r={2}
          fill="#ffd9a8"
          animate={{ opacity: [0.25, 1, 0.25] }}
          transition={{ duration: 0.9, repeat: Infinity }}
        />
      )}
    </svg>
  );
}

import { useLayoutEffect, useRef, useState } from "react";
import { invoke, isTauri } from "@tauri-apps/api/core";
import { spring } from "motion";
import { useReducedMotion } from "motion/react";
import { CARD_WIDTH, TODAY_WIDTH, companionCenter, geometry, pose, showsList, type IslandMode, type Pose } from "./geometry";

// visualDuration is when the main movement reads as complete. The tiny tail
// is allowed to settle before we start the two-second dwell timer.
// Give the shoulders a small lead. The lower edge then has room to grow
// and settles last. On close the list tucks in before the sides finish.
const OPEN = { visualDuration: 0.39, bounce: 0.20 };
const GROW = { visualDuration: 0.44, bounce: 0.22 };
const FOLD = { visualDuration: 0.34, bounce: 0.135 };
const TUCK = { visualDuration: 0.32, bounce: 0.135 };
const DOCK = { visualDuration: 0.34, bounce: 0.11 };

export function useIslandMotion(mode: IslandMode, rows: number, notice: boolean) {
  const reduced = useReducedMotion();
  const target = pose(mode, rows);
  const position = useRef(target);
  const velocity = useRef<Pose>({ dock: 0, open: 0, depth: 0, detail: 0 });
  const [frame, setFrame] = useState({ ...target, done: true });
  const settled = frame.done && frame.dock === target.dock &&
    frame.open === target.open && frame.depth === target.depth && frame.detail === target.detail;

  // Change the native hit region only at transition boundaries. There is no
  // round-trip to Windows in the animation loop.
  const movingChart = !!(frame.detail || target.detail);
  const box = settled ? geometry(mode, rows) : {
    width: movingChart ? TODAY_WIDTH : CARD_WIDTH,
    height: movingChart ? 568 : frame.open || target.open || frame.depth ? 298 : 50, top: 0,
  };
  // Size the second hit area around the speech bubble only. While moving,
  // allow for the mascot's full travel, including the tallest list.
  const tip = settled ? companionCenter(target) : null;
  useLayoutEffect(() => {
    if (!isTauri()) return;
    const bottom = box.top + box.height;
    // The 204px pill starts 28px before its tip. Allow 32px for mute and
    // a narrow shadow, without extending the whole panel's hit rectangle.
    const bubble = tip === null ? [-194, 40, 158, bottom + 72] :
      [tip - 38, bottom, tip + 214, bottom + 59];
    void invoke("set_island_region", { ...box, bubble: notice ? bubble : null }).catch(console.error);
  }, [box.width, box.height, box.top, notice, tip]);

  useLayoutEffect(() => {
    const timing = showsList(mode) ? OPEN : mode === "attached" ? DOCK : FOLD;
    const depthTiming = target.depth > position.current.depth ? GROW : TUCK;
    const keys = ["dock", "open", "depth", "detail"] as const;
    if (keys.every(k => position.current[k] === target[k] && !velocity.current[k])) return;
    if (reduced) {
      velocity.current = { dock: 0, open: 0, depth: 0, detail: 0 };
      position.current = target;
      setFrame({ ...target, done: true });
      return;
    }
    const axes = keys.map(k => spring({
      ...(k === "depth" ? depthTiming : timing),
      keyframes: [position.current[k], target[k]], velocity: velocity.current[k],
      restDelta: k === "depth" ? 0.17 : 0.0015, restSpeed: k === "depth" ? 6 : 0.04,
    }));
    const start = performance.now();
    let id: number;
    function tick(now: number) {
      const elapsed = Math.max(0, now - start);
      let done = true;
      keys.forEach((k, i) => {
        const axis = axes[i];
        const sample = axis.next(elapsed);
        // The dock is a physical stop. Its visual value is clamped at the
        // screen edge, so don't keep animating an invisible overshoot.
        const stopped = sample.done || (k === "dock" &&
          (target[k] === 1 ? sample.value >= 1 : sample.value <= 0));
        position.current[k] = stopped ? target[k] : sample.value;
        velocity.current[k] = stopped ? 0 : axis.velocity!(elapsed);
        if (!stopped) done = false;
      });
      setFrame({ ...position.current, done });
      if (!done) id = requestAnimationFrame(tick);
    }
    id = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(id);
  }, [mode, target.depth, reduced]);

  return { frame, settled };
}

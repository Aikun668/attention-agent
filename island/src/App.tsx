import { useCallback, useEffect, useRef, useState } from "react";
import { Island } from "./components/Island";
import { PaNotice } from "./components/PaNotice";
import { showsList, type IslandMode } from "./lib/geometry";
import { useAttnState } from "./lib/useAttnState";
import { useIslandMotion } from "./lib/useIslandMotion";
import { usePaNotice } from "./lib/usePaNotice";
import "./App.css";

function back(mode: IslandMode): IslandMode {
  if (mode === "today") return "expanded";
  return mode === "expanded" ? "capsule" : "attached";
}

export default function App() {
  const [mode, setMode] = useState<IslandMode>("attached");
  const { connected, state, today } = useAttnState(showsList(mode));
  const ready = connected && state?.ready === true;
  const lines = ready ? state.lines.filter(line => line.running) : [];
  const quiet = !!state?.paused || (state?.muted_until ?? 0) > Date.now();
  const { notice, dismiss, muteForHour } = usePaNotice(ready, state?.pa_alert, quiet);
  const warm = ready && !state.paused && (!!state.pa_warm || !!notice);
  const { frame, settled } = useIslandMotion(mode, lines.length, !!notice);
  const timer = useRef<number | undefined>(undefined);

  // This timer only controls the capsule after the user closes the task list.
  // A PA event never changes the user's pose or resets the timer.
  const startIdle = useCallback(() => {
    if (mode !== "capsule" || !settled) return;
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setMode("attached"), 2000);
  }, [mode, settled]);

  useEffect(() => {
    startIdle();
    return () => window.clearTimeout(timer.current);
  }, [startIdle]);

  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape" && !e.repeat) {
        if (notice) dismiss();
        else setMode(back);
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [notice, dismiss]);

  return <main className="shell"
    onContextMenu={e => {
      e.preventDefault();
      setMode(back);
    }}
    onPointerMove={e => {
      if (!e.buttons && (e.movementX || e.movementY)) startIdle();
    }}
    onPointerDown={e => {
      if (mode === "capsule") {
        window.clearTimeout(timer.current);
        (e.target as Element).setPointerCapture(e.pointerId);
      }
    }}
    onPointerUp={startIdle}
    onPointerCancel={startIdle}>
    <Island mode={mode} frame={frame} settled={settled} warning={warm} lines={lines}
      running={lines.length} connected={ready} today={today}
      onToday={() => setMode(mode === "today" ? "expanded" : "today")}
      onToggle={() => setMode(showsList(mode) ? "capsule" : "expanded")}>
      {notice && <PaNotice key={notice.ts} event={notice} onDismiss={dismiss} onMute={muteForHour} />}
    </Island>
  </main>;
}

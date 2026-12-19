import { useEffect, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
import { PaNotice } from "./components/PaNotice";
import { usePaNotice } from "./lib/usePaNotice";
import { Island } from "./components/Island";
import { geometry, type IslandMode } from "./lib/geometry";
import { useAttnState } from "./lib/useAttnState";
import "./App.css";

export default function App() {
  const [mode, setMode] = useState<IslandMode>("attached");
  const { connected, state } = useAttnState();
  const lines = connected ? (state?.lines ?? []).filter(line => line.running) : [];
  const { notice, dismiss, muteForHour } = usePaNotice(connected, state?.pa_alert);
  const { windowWidth, windowHeight, above, top } = geometry(mode, lines.length, !!notice);
  useEffect(() => {
    void invoke("set_island_bounds", { width: windowWidth, height: windowHeight, top })
      .catch(() => { /* Browser-only preview: the page owns its bounds. */ });
  }, [windowWidth, windowHeight, top]);

  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape") setMode(current => current === "expanded" ? "capsule" : "attached");
    }
    // A tiny context menu gesture re-docks the capsule without adding controls to the artwork.
    function dock(e: MouseEvent) { e.preventDefault(); setMode("attached"); }
    window.addEventListener("keydown", onKey);
    window.addEventListener("contextmenu", dock);
    return () => { window.removeEventListener("keydown", onKey); window.removeEventListener("contextmenu", dock); };
  }, []);
  return <main className={notice ? "shell shell--pa" : "shell"} style={{ paddingTop: above }}>
    <Island mode={mode} lines={lines} running={state?.counts.running ?? 0} connected={connected} onChange={setMode}/>
    {notice && <PaNotice event={notice} onDismiss={dismiss} onMute={muteForHour} />}
  </main>;
}

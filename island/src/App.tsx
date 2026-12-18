import { useCallback, useEffect, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
import { AnimatePresence } from "motion/react";
import { Capsule } from "./components/Capsule";
import { Card } from "./components/Card";
import { useAttnState } from "./lib/useAttnState";
import "./App.css";

interface Bounds {
  width: number;
  height: number;
}

const COLLAPSED: Bounds = { width: 160, height: 44 };
const EXPANDED: Bounds = { width: 320, height: 400 };

async function setBounds(bounds: Bounds): Promise<void> {
  try {
    await invoke("set_island_bounds", { ...bounds });
  } catch {
    // dev server reload / missing permission: window just stays its current size
  }
}

function App() {
  const [expanded, setExpanded] = useState(false);
  const { connected, state } = useAttnState();
  const running = state?.counts.running ?? 0;
  const lines = state?.lines ?? [];

  useEffect(() => {
    setBounds(expanded ? EXPANDED : COLLAPSED);
  }, [expanded]);

  const expand = useCallback(() => setExpanded(true), []);
  const collapse = useCallback(() => setExpanded(false), []);

  return (
    <div className="shell">
      <AnimatePresence mode="wait" initial={false}>
        {expanded ? (
          <Card key="card" running={running} lines={lines} connected={connected} onClose={collapse} />
        ) : (
          <Capsule key="capsule" running={running} connected={connected} onClick={expand} />
        )}
      </AnimatePresence>
    </div>
  );
}

export default App;

import { useEffect, useRef, useState } from "react";
import type { PaAlert } from "./types";

const MUTE_KEY = "pa-muted-until";
const ONE_HOUR = 3_600_000;

function savedMute(): number {
  try { return Number(localStorage.getItem(MUTE_KEY)) || 0; }
  catch { return 0; }
}

/** Each backend event is only shown once; no replay on startup/reconnect. */
export function usePaNotice(connected: boolean, event?: PaAlert | null) {
  const [notice, setNotice] = useState<PaAlert | null>(null);
  const [muteUntil, setMuteUntil] = useState(savedMute);
  const openedAt = useRef(Date.now());
  const shownTs = useRef(0);

  useEffect(() => {
    if (!connected || !event || muteUntil > Date.now()) {
      setNotice(null);
      return;
    }
    if (event.ts < openedAt.current || event.ts <= shownTs.current ||
        event.expires_at <= Date.now()) return;
    shownTs.current = event.ts;
    setNotice(event);
  }, [connected, event, muteUntil]);

  useEffect(() => {
    if (!notice) return;
    const timer = window.setTimeout(() => setNotice(null),
      Math.max(0, Math.min(5000, notice.expires_at - Date.now())));
    return () => window.clearTimeout(timer);
  }, [notice]);

  function muteForHour() {
    const until = Date.now() + ONE_HOUR;
    try { localStorage.setItem(MUTE_KEY, String(until)); } catch { /* still mute this window */ }
    setMuteUntil(until);
    setNotice(null);
  }

  return { notice, dismiss: () => setNotice(null), muteForHour };
}

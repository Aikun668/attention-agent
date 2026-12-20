import { useCallback, useEffect, useRef, useState } from "react";
import type { PaAlert } from "./types";

const MUTE_KEY = "pa-muted-until";
const ONE_HOUR = 3_600_000;

function savedMute(): number {
  try { return Number(localStorage.getItem(MUTE_KEY)) || 0; }
  catch { return 0; }
}

/** Each backend event is only shown once; no replay on startup/reconnect. */
export function usePaNotice(ready: boolean, event: PaAlert | null | undefined, quiet: boolean) {
  const [notice, setNotice] = useState<PaAlert | null>(null);
  const [muteUntil, setMuteUntil] = useState(savedMute);
  const wasReady = useRef(false);
  const shownTs = useRef(0);

  useEffect(() => {
    const firstFrame = !wasReady.current;
    wasReady.current = ready;
    const now = Date.now();
    if (!ready || firstFrame || quiet || muteUntil > now) {
      if (event) shownTs.current = Math.max(shownTs.current, event.ts);
      setNotice(null);
      return;
    }
    // The server expiry gates delivery, not how long the user can read it.
    if (!event || event.expires_at <= now || event.ts <= shownTs.current) return;
    shownTs.current = event.ts;
    setNotice(event);
  }, [ready, event, quiet, muteUntil]);

  const dismiss = useCallback(() => setNotice(null), []);
  useEffect(() => {
    if (!notice) return;
    const timer = window.setTimeout(dismiss, 5000);
    return () => window.clearTimeout(timer);
  }, [notice, dismiss]);

  function muteForHour() {
    const until = Date.now() + ONE_HOUR;
    try { localStorage.setItem(MUTE_KEY, String(until)); } catch { /* still mute this window */ }
    setMuteUntil(until);
    setNotice(null);
  }

  return { notice, dismiss, muteForHour };
}

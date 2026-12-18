import { useEffect, useRef, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
import type { ApiInfo, AttnState } from "./types";

const RETRY_MS = 3000;

interface ConnectionHandle {
  stopped: boolean;
  timer?: number;
  socket?: WebSocket;
}

async function fetchApiInfo(): Promise<ApiInfo | null> {
  try {
    return await invoke<ApiInfo | null>("read_api_info");
  } catch {
    return null;
  }
}

function parseStateFrame(raw: unknown): AttnState | null {
  if (typeof raw !== "string") return null;
  try {
    const msg: unknown = JSON.parse(raw);
    if (typeof msg !== "object" || msg === null) return null;
    const typed = msg as { type?: unknown; data?: unknown };
    return typed.type === "state" ? (typed.data as AttnState) : null;
  } catch {
    return null;
  }
}

function openSocket(
  info: ApiInfo,
  handle: ConnectionHandle,
  onState: (s: AttnState | null) => void,
  onConnected: (v: boolean) => void,
  retry: () => void,
): void {
  const ws = new WebSocket(`ws://127.0.0.1:${info.port}/ws`);
  handle.socket = ws;
  ws.onopen = () => onConnected(true);
  ws.onmessage = (ev: MessageEvent<unknown>) => {
    const parsed = parseStateFrame(ev.data);
    if (parsed) onState(parsed);
  };
  ws.onclose = () => {
    onConnected(false);
    onState(null);
    retry();
  };
  ws.onerror = () => ws.close();
}

interface AttnConnection {
  connected: boolean;
  state: AttnState | null;
}

/** Connects to attnd's local WebSocket (port read from `<ATTN_HOME>/api.json` via Rust), and
 * auto-retries when attnd isn't up yet or the connection drops. */
export function useAttnState(): AttnConnection {
  const [connected, setConnected] = useState(false);
  const [state, setState] = useState<AttnState | null>(null);
  const handleRef = useRef<ConnectionHandle>({ stopped: false });

  useEffect(() => {
    const handle = handleRef.current;
    handle.stopped = false;

    const retry = (): void => {
      if (handle.stopped) return;
      handle.timer = window.setTimeout(connect, RETRY_MS);
    };

    const connect = async (): Promise<void> => {
      if (handle.stopped) return;
      const info = await fetchApiInfo();
      if (!info) {
        retry();
        return;
      }
      openSocket(info, handle, setState, setConnected, retry);
    };

    connect();

    return () => {
      handle.stopped = true;
      window.clearTimeout(handle.timer);
      handle.socket?.close();
    };
  }, []);

  return { connected, state };
}

import { useEffect, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
import type { ApiInfo, AttnState, TodayData } from "./types";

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

type Frame = { type: "state"; data: AttnState } | { type: "today"; data: TodayData | null };

function parseFrame(raw: unknown): Frame | null {
  if (typeof raw !== "string") return null;
  try {
    const msg: unknown = JSON.parse(raw);
    if (typeof msg !== "object" || msg === null) return null;
    const typed = msg as Frame;
    if (typed.type === "state" && typed.data) return typed;
    if (typed.type === "today") {
      const d = typed.data;
      if (d && Array.isArray(d.bins) && Array.isArray(d.visits) && Array.isArray(d.labels)
          && Array.isArray(d.slots) && d.periods?.all && d.periods.am && d.periods.pm
          && Number.isFinite(d.day) && d.step > 0) return typed;
      return { type: "today", data: null };
    }
    return null;
  } catch {
    return null;
  }
}

function openSocket(
  info: ApiInfo,
  handle: ConnectionHandle,
  onState: (s: AttnState | null) => void,
  onConnected: (socket: WebSocket | null) => void,
  onToday: (data: TodayData | null) => void,
  retry: () => void,
): void {
  const ws = new WebSocket(`ws://127.0.0.1:${info.port}/ws`);
  handle.socket = ws;
  ws.onopen = () => onConnected(ws);
  ws.onmessage = (ev: MessageEvent<unknown>) => {
    if (handle.stopped) return;
    const parsed = parseFrame(ev.data);
    if (parsed?.type === "state") onState(parsed.data);
    if (parsed?.type === "today") onToday(parsed.data);
  };
  ws.onclose = () => {
    if (handle.stopped) return;
    onConnected(null);
    onState(null);
    retry();
  };
  ws.onerror = () => ws.close();
}

interface AttnConnection {
  connected: boolean;
  state: AttnState | null;
  today: TodayData | null | undefined;
}

/** Connects to attnd's local WebSocket (port read from `<ATTN_HOME>/api.json` via Rust), and
 * auto-retries when attnd isn't up yet or the connection drops. */
export function useAttnState(showList: boolean): AttnConnection {
  const [socket, setSocket] = useState<WebSocket | null>(null);
  const [state, setState] = useState<AttnState | null>(null);
  const [today, setToday] = useState<TodayData | null>();

  useEffect(() => {
    setToday(undefined);
    if (!socket || !showList) return;
    const request = () => {
      if (socket.readyState === WebSocket.OPEN) socket.send("today");
    };
    request();
    const refresh = window.setInterval(request, 15000);
    // Older daemons ignore the command. Keep the task list usable.
    const timeout = window.setTimeout(() => setToday(data => data ?? null), 4000);
    return () => {
      window.clearInterval(refresh);
      window.clearTimeout(timeout);
    };
  }, [socket, showList]);

  useEffect(() => {
    const handle: ConnectionHandle = { stopped: false };

    const retry = (): void => {
      if (handle.stopped) return;
      handle.timer = window.setTimeout(connect, RETRY_MS);
    };

    const connect = async (): Promise<void> => {
      if (handle.stopped) return;
      const info = await fetchApiInfo();
      if (handle.stopped) return;
      if (!info) {
        retry();
        return;
      }
      openSocket(info, handle, setState, setSocket, setToday, retry);
    };

    connect();

    return () => {
      handle.stopped = true;
      window.clearTimeout(handle.timer);
      handle.socket?.close();
    };
  }, []);

  return { connected: !!socket, state, today };
}

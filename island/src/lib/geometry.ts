export type IslandMode = "attached" | "capsule" | "expanded" | "today";
export const MAX_VISIBLE_ROWS = 5;
export const CARD_WIDTH = 308;
export const TODAY_WIDTH = 368;
export const TODAY_HEIGHT = 296;
export const PREVIEW_HEIGHT = 26;
const ROW_HEIGHT = 42;
const HEADER = 37;

export function showsList(mode: IslandMode) {
  return mode === "expanded" || mode === "today";
}

export function listHeight(rows: number, today: boolean) {
  // Leave room below the data panel for the mascot's reminder on short displays.
  const available = Math.min(window.innerHeight, window.screen.availHeight);
  const fit = Math.floor((available - HEADER - TODAY_HEIGHT - 70) / ROW_HEIGHT);
  const limit = today ? Math.min(MAX_VISIBLE_ROWS, fit) : MAX_VISIBLE_ROWS;
  return Math.max(1, Math.min(rows, limit)) * ROW_HEIGHT;
}

// All three poses share the same center line. The bottom of the dock and the
// capsule is at y=44. Only the top pulls away when the capsule detaches.
export function geometry(mode: IslandMode, rows: number) {
  const width = { attached: 284, capsule: 198, expanded: CARD_WIDTH, today: TODAY_WIDTH }[mode];
  const today = mode === "today";
  const height = mode === "attached" ? 44 : mode === "capsule" ? 34 :
    HEADER + listHeight(rows, today) + (today ? TODAY_HEIGHT : PREVIEW_HEIGHT);
  return { width, height, top: mode === "attached" ? 0 : 10 };
}

export function ramp(x: number, from = 0, to = 1) {
  const t = Math.min(1, Math.max(0, (x - from) / (to - from)));
  return t * t * (3 - 2 * t);
}

export type Pose = { dock: number; open: number; depth: number; detail: number };

// Horizontal offset from the window center. Both the speech tail and the
// Windows hit region track the mascot through all three poses.
export function companionCenter({ dock, open, detail }: Pose) {
  return -63 - 12 * dock - 59 * open - (TODAY_WIDTH - CARD_WIDTH) / 2 * detail;
}

export function pose(mode: IslandMode, rows: number): Pose {
  return {
    dock: Number(mode === "attached"),
    open: Number(showsList(mode)),
    depth: showsList(mode) ? geometry(mode, rows).height - 34 : 0,
    detail: Number(mode === "today"),
  };
}

// Match each of the notch's four cubic curves to one corner of the floating
// shell. Using one outline also keeps the rim, fill and shadow in register.
export function outline(p: Pose) {
  const dock = Math.min(1, Math.max(0, p.dock));
  const open = Math.max(0, p.open);
  const lift = 1 - dock;
  const pull = dock * lift * 4;
  const top = 10 * lift;
  // A tiny compression on landing belongs to the shell, never to the text.
  const width = 198 + dock * 86 + p.open * 110 + 37 * open * (1 - open)
    + (TODAY_WIDTH - CARD_WIDTH) * p.detail;
  const height = 44 + Math.max(-1, p.depth) - top + 2.2 * pull;
  const mid = width / 2;
  const r = Math.min(16.25 + 6 * open, height / 2 - 0.75);
  const bottom = height - 0.75;
  // The two concave shoulders turn into convex, circular corners as they lift.
  // Let the shoulders round out before revealing the list. The top peels
  // away at its ends first and keeps a little contact near the center.
  const shoulder = dock * (1 - ramp(open, 0, 0.54));
  const blend = (round: number, attached: number) => round + (attached - round) * shoulder;
  const start = mid - blend(r + 0.75, 0);
  const cap = -1.9 * dock + 0.75 * lift;
  const tip = cap - pull * 5 * (1 - ramp(open, 0, 0.62));
  const a = mid - blend(0.75 + r * 0.448, 15);
  const b = mid - blend(0.75, 26);
  const by = blend(0.75 + r * 0.448, 9);
  const side = mid - blend(0.75, 31);
  const sy = blend(0.75 + r, 24);
  const ey = Math.max(sy, bottom - blend(r, 19.25));
  const c = mid - blend(0.75, 35);
  const cy = bottom - blend(r * 0.448, 7.25);
  const d = mid - blend(0.75 + r * 0.448, 42);
  const end = mid - blend(r + 0.75, 52);
  const path = [
    "M", mid - start, cap,
    "C", mid - a, cap, mid - b, by, mid - side, sy,
    "V", ey,
    "C", mid - c, cy, mid - d, bottom, mid - end, bottom,
    "H", mid + end,
    "C", mid + d, bottom, mid + c, cy, mid + side, ey,
    "V", sy,
    "C", mid + b, by, mid + a, cap, mid + start, cap,
    "C", mid + 34, cap, mid + 28, tip, mid, tip,
    "S", mid - 34, cap, mid - start, cap, "Z",
  ].join(" ");
  return { width, height, top, path, dock, open };
}

export type IslandMode = "attached" | "capsule" | "expanded";
export const MAX_VISIBLE_ROWS = 5;
export const PA_NOTICE_WIDTH = 528;
const PA_NOTICE_SPACE = 54;

// Approved three-state dimensions: logical CSS pixels shared by the native shell and UI.
export function geometry(mode: IslandMode, rows: number, hasPaNotice = false) {
  const width = { attached: 284, capsule: 198, expanded: 308 }[mode];
  const height = mode === "attached" ? 44 : mode === "capsule" ? 34 :
    48 + Math.max(1, Math.min(rows, MAX_VISIBLE_ROWS)) * 42;
  const above = mode === "attached" ? 0 : 4;
  return { width, height, above,
    windowWidth: (hasPaNotice ? Math.max(width, PA_NOTICE_WIDTH) : width) + 28,
    windowHeight: height + above + 18 + (hasPaNotice ? PA_NOTICE_SPACE : 0),
    top: mode === "attached" ? 0 : 6 };
}

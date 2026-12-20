export interface LineRow {
  session_id: string;
  label: string | null;
  tool: string | null;
  project_id: string | number | null;
  project: string | null;
  main: boolean;
  running: boolean;
  unread: boolean;
  last_activity: number;
}

export interface Counts {
  lines: number;
  projects: number;
  off_main: number;
  running: number;
  unread: number;
}

export interface PaAlert {
  id: number;
  ts: number;
  expires_at: number;
  sessions: number;
  switches: number;
  window_minutes: number;
}

export interface AttnState {
  pa_alert?: PaAlert | null;
  pa_warm?: boolean;
  paused?: boolean;
  muted_until?: number | null;
  ts: number;
  ready: boolean;
  counts: Counts;
  lines: LineRow[];
}

export interface ApiInfo {
  port: number;
  pid: number;
  api_version: number;
  url: string;
}

export interface ActivityBin {
  peak: number;
  running: number;
  complete: number;
  other: number;
}

export type Visit = [start: number, end: number, labelIndex: number];
export type Period = "all" | "am" | "pm";
export interface TimeRange { start: number; end: number }

export interface TodayData extends TimeRange {
  day: number;
  step: number;
  labels: string[];
  slots: number[];
  periods: Record<Period, TimeRange & { order: number[]; longest: Visit | null }>;
  visits: Visit[];
  bins: ActivityBin[];
}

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

export interface AttnState {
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

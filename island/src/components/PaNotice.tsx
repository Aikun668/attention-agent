import type { PaAlert } from "../lib/types";

type Props = { event: PaAlert; onDismiss: () => void; onMute: () => void };

/** A brief, in-place hint. It never changes the island's selected mode or calls focus(). */
export function PaNotice({ event, onDismiss, onMute }: Props) {
  return <aside className="pa-notice" aria-label="小克的注意力提醒">
    <span className="pa-notice-dot" aria-hidden="true" />
    <span role="status">近 {event.window_minutes} 分钟在 {event.sessions} 个对话间来回发了 {event.switches} 次，要不要先留一个？</span>
    <button type="button" onClick={onMute}>静音 1 小时</button>
    <button type="button" onClick={onDismiss} aria-label="关闭注意力提醒">×</button>
  </aside>;
}

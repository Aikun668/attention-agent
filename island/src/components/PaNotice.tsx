import type { PaAlert } from "../lib/types";

type Props = { event: PaAlert; onDismiss: () => void; onMute: () => void };

/** A brief, in-place hint. It never changes the island's selected mode or calls focus(). */
export function PaNotice({ event, onDismiss, onMute }: Props) {
  return <aside className="pa-notice" aria-label="小克的注意力提醒">
    <span role="status">最近 {event.window_minutes} 分钟，切换有点频繁</span>
    <button className="pa-dismiss" type="button" onClick={onDismiss} aria-label="关闭注意力提醒" />
    <button className="pa-mute" type="button" onClick={onMute} title="静音 1 小时" aria-label="静音 1 小时">
      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor"
        strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="M3 3l18 18M10 21h4M6 7q-1 2-1 5l-2 5h14M9 4a7 7 0 0 1 10 6v2l1 2" />
      </svg>
    </button>
  </aside>;
}

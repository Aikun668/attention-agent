import { useEffect, useMemo, useState } from "react";
import type { KeyboardEvent, MouseEvent } from "react";
import { PREVIEW_HEIGHT, ramp } from "../lib/geometry";
import type { Period, TimeRange, TodayData, Visit } from "../lib/types";
import { ChevronMark } from "./Capsule";
import { ActivityPlot, Bands, clipVisits, clock, duration, fraction, ink, Ribbon, span, TimeAxis } from "./AttentionCharts";
import "./Today.css";

const periods = [["all", "全天"], ["am", "上午"], ["pm", "下午"]] as const;

function Dot({ color }: { color: string }) {
  return <i className="dot" style={{ background: color }} />;
}

// Preserve the distinctive end of titles sharing the same project prefix.
function shortTitle(data: TodayData, order: number[], i: number) {
  const name = data.labels[i];
  const peers = order.slice(0, 3).filter(j => j !== i);
  if (peers.some(j => data.labels[j] === name)) return (data.slots[i] + 1) + " · " + name;
  const chars = Array.from(name);
  if (chars.length <= 5) return name;
  let prefix = 0;
  for (const j of peers) {
    const other = Array.from(data.labels[j]);
    let k = 0;
    while (k < chars.length && chars[k] === other[k]) k++;
    prefix = Math.max(prefix, k);
  }
  return prefix < 4 ? name : "…" + chars.slice(Math.min(prefix, chars.length - 3)).join("").trimStart();
}

function Trail({ data, range, back }: { data: TodayData; range: TimeRange; back: () => void }) {
  const visits = useMemo(() => clipVisits(data.visits, range), [data, range]);
  const [active, setActive] = useState<Visit>();
  const [opened, setOpened] = useState<Visit>();
  return <div className="time-detail">
    <div className="detail-head">
      <strong>{span(range.start, range.end)}</strong>
      <button type="button" onClick={back}>返回总览</button>
    </div>
    <Ribbon data={data} range={range} visits={visits} marked={active} />
    <TimeAxis range={range} step={60_000} />
    <div className="visit-list" tabIndex={0} aria-label="时段内的停留明细" onPointerLeave={() => setActive(undefined)}>
      {visits.map(v => <button key={v[0] + "-" + v[2]} type="button" onPointerEnter={() => setActive(v)}
          onFocus={() => setActive(v)} onBlur={() => setActive(undefined)}
          onClick={() => setOpened(v === opened ? undefined : v)} aria-expanded={v === opened}
          title={data.labels[v[2]]}>
        <Dot color={ink(data, v[2])} />
        <bdi>{data.labels[v[2]]}</bdi><strong>{duration(v[1] - v[0])}</strong>
        <time>{span(v[0], v[1], true)}</time>
      </button>)}
      {!visits.length && <span>这段时间没有识别到前台对话</span>}
    </div>
  </div>;
}

type Point = { at: number; ribbon?: boolean };
type Lock = Point & { snapshot: TodayData; longest?: Visit };

function Charts({ source }: { source: TodayData }) {
  const [part, setPart] = useState<Period>("all");
  const [lock, setLock] = useState<Lock>();
  const [hover, setHover] = useState<Point>();
  const [legend, setLegend] = useState<number>();
  const [chosen, setChosen] = useState<number>();
  const [more, setMore] = useState(false);
  const [zoom, setZoom] = useState(false);

  // Pin a complete response, not an array offset. The next poll can reorder
  // titles and extend both axes. Releasing immediately returns to live data.
  const data = lock?.snapshot ?? source;
  const range = data.periods[part];
  const { order, longest } = range;
  const visits = useMemo(() => clipVisits(data.visits, range), [data, range]);
  const first = Math.round((range.start - data.start) / data.step);
  const last = Math.ceil((range.end - data.start) / data.step) - 1;
  const selected = lock ?? hover;
  const indexAt = (t: number) => Math.max(first, Math.min(last, Math.floor((t - data.start) / data.step)));
  const index = selected ? indexAt(selected.at) : last;
  const start = data.start + index * data.step;
  const binRange = { start, end: Math.min(start + data.step, range.end) };
  const bin = data.bins[index];
  const liveStart = data.start + last * data.step;
  const current = range.end === data.end && range.end < liveStart + data.step
    ? { start: liveStart, end: range.end } : undefined;
  const bands = { range, selected: selected ? binRange : undefined, current, pinned: !!lock };
  const highlight = legend ?? chosen;
  const label = highlight == null ? -1 : data.slots.indexOf(highlight);
  const marker = lock?.longest;
  const pointed = hover?.ribbon && (!lock || indexAt(hover.at) === index) ? hover.at : undefined;
  const stay = pointed !== undefined ? visits.find(([a, b]) => a <= pointed && pointed < b) : marker;
  const tipAt = pointed ?? (marker && !hover ? lock?.at : undefined);
  const total = bin ? bin.complete + bin.running + bin.other : 0;
  const time = span(binRange.start, binRange.end);
  const hasActivity = visits.length > 0 || data.bins.slice(first, last + 1).some(
    b => b.peak > 0 || b.complete > 0 || b.running > 0 || b.other > 0);
  const canView = range.start < range.end && !!bin && hasActivity;
  const detail = canView ? time + "，并行峰值 " + bin.peak + "，切换 " + total +
    " 次，切到执行中 " + bin.running + " 次，已完成 " + bin.complete + " 次，其他 " + bin.other + " 次" : "";

  function clear() {
    setLock(undefined);
    setHover(undefined);
    setLegend(undefined);
    setChosen(undefined);
    setMore(false);
    setZoom(false);
  }

  useEffect(() => {
    if (!zoom && !more && !lock && chosen == null) return;
    function escape(e: globalThis.KeyboardEvent) {
      if (e.key !== "Escape" || e.repeat || document.querySelector(".pa-notice")) return;
      e.stopPropagation();
      if (zoom) setZoom(false);
      else if (more) { setMore(false); setLegend(undefined); }
      else clear();
    }
    document.addEventListener("keydown", escape, true);
    return () => document.removeEventListener("keydown", escape, true);
  }, [zoom, more, lock, chosen]);

  function pin(point: Point, stay?: Visit) {
    const release = lock && (stay ? !!marker : indexAt(point.at) === index);
    clear();
    if (!release) setLock({ ...point, snapshot: data, longest: stay });
  }

  function navigate(e: KeyboardEvent, ribbon: boolean) {
    if (e.key === " " || e.key === "Enter") {
      e.preventDefault();
      pin({ at: start, ribbon });
      return;
    }
    if (!["Home", "End", "ArrowLeft", "ArrowRight"].includes(e.key)) return;
    e.preventDefault();
    const to = e.key === "Home" ? first : e.key === "End" ? last :
      Math.min(last, Math.max(first, index + (e.key === "ArrowRight" ? 1 : -1)));
    clear();
    setLock({ at: data.start + to * data.step, snapshot: data, ribbon });
  }

  function cursor(ribbon: boolean) {
    function position(e: MouseEvent<HTMLDivElement>) {
      const r = e.currentTarget.getBoundingClientRect();
      const x = Math.min(1, Math.max(0, (e.clientX - r.left) / r.width));
      return { at: Math.min(range.end - 1, range.start + Math.floor(x * (range.end - range.start))), ribbon };
    }
    return <div className={ribbon ? "chart-cursor ribbon-cursor" : "chart-cursor switch-chart"}
        role="slider" aria-label={ribbon ? "按对话停留选择时段" : "按并行峰值与切换次数选择时段"}
        aria-valuemin={1} aria-valuemax={last - first + 1} aria-valuenow={index - first + 1}
        aria-valuetext={detail} tabIndex={0}
        onPointerMove={e => setHover(position(e))} onPointerLeave={() => setHover(undefined)}
        onClick={e => pin(position(e))} onKeyDown={e => navigate(e, ribbon)}>
      <Bands {...bands} />
    </div>;
  }

  function chat(i: number, full = false) {
    const slot = data.slots[i];
    return <button key={slot} type="button" aria-pressed={chosen === slot} aria-label={data.labels[i]}
        onPointerEnter={() => setLegend(slot)} onPointerLeave={() => setLegend(undefined)}
        onFocus={e => { if (e.currentTarget.matches(":focus-visible")) setLegend(slot); }}
        onBlur={() => setLegend(undefined)}
        onClick={() => {
          clear();
          setChosen(chosen === slot ? undefined : slot);
        }}>
      <Dot color={ink(data, i)} /><bdi>{full ? data.labels[i] : shortTitle(data, order, i)}</bdi>
    </button>;
  }

  return <>
    <div className="view-tabs" role="group" aria-label="查看时段">
      {periods.map(([id, text]) => <button type="button" key={id} aria-pressed={part === id}
        onClick={() => { clear(); setPart(id); }}>{text}</button>)}
    </div>
    {!canView ? <div className="today-empty" role="status">
      {part === "pm" ? "下午还没有记录" : part === "am" ? "上午没有记录" : "今天还没有对话记录"}
    </div> : zoom ? <Trail data={data} range={binRange} back={() => setZoom(false)} /> : <>
      <div className="chart-key chats">
        {order.slice(0, 3).map(i => chat(i))}
        {order.length > 3 && <button className="more-chats" type="button" aria-expanded={more}
          onClick={() => { setMore(!more); setLegend(undefined); setHover(undefined); }}>
          其他 +{order.length - 3}
        </button>}
        <span title="离开、闲置、暂停或未识别到对话"><Dot color="#bec1cd" />未记录</span>
      </div>
      <div className="time-track">
        <Ribbon data={data} range={range} visits={visits} highlight={highlight} marked={marker} />
        {cursor(true)}
        <TimeAxis range={range} step={data.step} />
        {!more && label >= 0 && <div className="time-tip name-tip" role="tooltip">
          <Dot color={ink(data, label)} /><bdi>{data.labels[label]}</bdi>
        </div>}
        {!more && label < 0 && tipAt !== undefined &&
          <div className="time-tip stay-tip" role="tooltip"
              style={{ left: "clamp(-8px, calc(" + (100 * fraction(range, tipAt)) + "% - 104px), 112px)" }}>
            {stay ? <>
              <strong><Dot color={ink(data, stay[2])} /><bdi>{data.labels[stay[2]]}</bdi></strong>
              <time>{span(stay[0], stay[1], true)} · {duration(stay[1] - stay[0])}</time>
            </> : <time>{clock(tipAt, true)} · 未记录</time>}
          </div>}
      </div>
      {more && <div className="more-panel">
        <div className="detail-head"><strong>其他对话</strong>
          <button type="button" onClick={() => { setMore(false); setLegend(undefined); }}>收起</button>
        </div>
        <div className="chat-menu">{order.slice(3).map(i => chat(i, true))}</div>
      </div>}
      <div className="activity">
        <ActivityPlot data={data} range={range} />
        {cursor(false)}
        <TimeAxis range={range} step={data.step} />
      </div>
      <div className="reading" aria-live="polite" title={detail}>
        <time>{time}</time>
        <span>并行 <b>{bin.peak}</b></span><span>切换 <b>{total}</b></span>
        <span>切到执行中 <b>{bin.running}</b></span>
      </div>
      <div className="inspect">
        <button type="button" className="longest" disabled={!longest} aria-pressed={!!marker}
            title="定位最长的一段连续停留"
            onClick={() => longest && pin({ at: Math.floor((longest[0] + longest[1]) / 2) }, longest)}>
          最长连续停留 <b>{longest ? duration(longest[1] - longest[0]) : "—"}</b>
          {longest && <svg viewBox="0 0 10 12"><path d="M3 2l4 4-4 4" /></svg>}
        </button>
        {lock && <button className="release" type="button" onClick={clear} title="取消锁定，恢复实时显示">已锁定 ×</button>}
        {!lock && current && index === last && <span className="in-progress">进行中</span>}
        <button type="button" className="zoom" onClick={() => {
          if (!lock) setLock({ at: start, snapshot: data });
          setHover(undefined);
          setZoom(true);
        }}>
          <svg viewBox="0 0 16 16"><circle cx="6.8" cy="6.8" r="5" />
            <path d="M10.5 10.5L14.4 14.4M4.5 6.8H9.1M6.8 4.5V9.1" /></svg>
          放大
        </button>
      </div>
    </>}
  </>;
}

type Props = {
  data?: TodayData | null; connected: boolean; expanded: boolean; onToggle: () => void;
  top: number; height: number; detail: number;
};

export function Today({ data, connected, expanded, onToggle, top, height, detail }: Props) {
  const empty = !connected ? "未连接到本机后台" : data === undefined ? "正在读取今日注意力…" :
    !data ? "暂时读不到今日注意力，请检查后台版本" : null;
  const progress = ramp(detail, .04, .85);
  return <div className="today" style={{ top, opacity: ramp(height - top, 0, PREVIEW_HEIGHT) }}>
    <button type="button" className="today-toggle" aria-expanded={expanded}
      aria-label={expanded ? "收起今日注意力" : "展开今日注意力"} onClick={onToggle}
      title={expanded ? "收起今日注意力" : "查看今日注意力"}
      style={{ height: PREVIEW_HEIGHT + 14 * progress }}>
      <span className="preview-strip" style={{ opacity: 1 - ramp(progress, 0, .4) }}>
        {data ? <Ribbon data={data} range={data} visits={data.visits} mini /> : <span className="ribbon mini" />}
      </span>
      <span className="today-title" style={{ opacity: progress }}>今日注意力</span>
      <svg className="today-arrow" viewBox="0 0 20 14" aria-hidden="true"
        style={{ width: 9 + 4 * progress, transform: "rotate(" + 90 * (1-progress) + "deg)" }}>
        <ChevronMark shape={-1} />
      </svg>
    </button>
    {(expanded || progress > 0) && <div className="chart-body" inert={!expanded}
        style={{ opacity: ramp(detail, .32, .94) }}>
      {empty || !data ? <div className="today-empty" role="status">{empty}</div> :
        <Charts source={data} key={data.day} />}
    </div>}
  </div>;
}

import { useEffect, useMemo, useState, type CSSProperties } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api, capabilities } from "../data/session";
import { useLibrary } from "../data/context";
import { useLibraryDay } from "../hooks/library-day";
import { reportBuckets } from "../lib/report-periods";
import { normalizePlanDate, shiftPlanDate } from "../lib/domain";
import { Icon, type Tone } from "../components/Primitives";
import {
  BarChart,
  Donut,
  HBars,
  Insight,
  Kpi,
  Legend,
  Meter,
  type Bin,
  type Segment,
} from "../components/Charts";
import { PeriodButton } from "../captures/Periods";
import "../styles/reports.css";
import TimeReport, { type TimeData } from "./TimeReport";

const sections = {
  all: "总览",
  task: "任务",
  project: "项目",
  note: "笔记",
  clip: "剪藏",
  area: "领域",
  time: "时间",
};
const statuses: Record<string, string> = {
  Todo: "待处理",
  Doing: "进行中",
  Done: "已完成",
  Paused: "暂停",
  Cancelled: "已取消",
  read: "已读",
  reading: "在读",
  unread: "未读",
  Archived: "归档",
};
type Item = {
  id: string;
  title: string;
  status: string;
  active: boolean;
  overdue?: boolean;
  missed?: boolean;
  on_time?: boolean | null;
  total?: number;
  done?: number;
  direct?: number;
  derived?: boolean;
  create?: string[];
  complete?: string[];
  save?: string[];
  read?: string[];
};
type Report = {
  start: string;
  end: string;
  version: string;
  time?: TimeData;
  timezone: string;
  as_of: string;
  history_since?: string;
  unavailable: number;
  groups: Record<string, Item[]>;
};
type Metric = {
  name: string;
  kind: string;
  items: Item[];
  value?: string;
  hint?: string;
  /** status：当前状态构成；type：新增笔记的类型构成。这两类显示在环形图图例中。 */
  group?: "status" | "type";
  status?: string;
  tone?: Tone;
  icon?: string;
  ratio?: number | null;
};
type Action = "create" | "complete" | "save" | "read";

const kindTone: Record<string, Tone> = {
  task: "blue",
  note: "violet",
  project: "teal",
  area: "amber",
  clip: "rose",
};
const kindIcon: Record<string, string> = {
  task: "tasks",
  note: "book",
  project: "layers",
  area: "half",
  clip: "archive",
};
const overviewNames: Record<string, string> = {
  task: "未完成任务",
  note: "活动笔记",
  clip: "未读与在读",
  project: "进行中项目",
  area: "未归档领域",
};
const statusTone: Record<string, Tone> = {
  Todo: "slate",
  Doing: "blue",
  Paused: "amber",
  Done: "teal",
  Cancelled: "rose",
  Archived: "slate",
  unread: "amber",
  reading: "blue",
  read: "teal",
};
const statusOrder = [
  "Doing",
  "Todo",
  "Paused",
  "Done",
  "Cancelled",
  "Archived",
  "unread",
  "reading",
  "read",
];
const typeTones: Tone[] = ["violet", "blue", "teal", "amber", "rose", "slate"];
const rank = (status: string) =>
  statusOrder.includes(status) ? statusOrder.indexOf(status) : 99;
const url = (kind: string, id: string) =>
  (({
    task: "/planner?task=",
    note: "/notes/",
    project: "/projects/",
    area: "/projects/areas/",
    clip: "/resources?clip=",
  })[kind] || "/") + id;
const ratio = (n: number, d: number) =>
  d ? Number(((n * 100) / d).toFixed(1)) + "%" : "—";
const share = (n: number, d: number) => (d ? n / d : null);
const label = (status: string) => statuses[status] || status;

function metrics(report: Report, kind: string) {
  const cards: Metric[] = [];
  const items = report.groups[kind] || [];
  const active = items.filter((i) => i.active);
  function metric(name: string, rows: Item[], extra: Partial<Metric> = {}) {
    cards.push({ name, kind, items: rows, ...extra });
  }
  if (kind === "all") {
    for (const [key, rows] of Object.entries(report.groups)) {
      const live = rows.filter((i) => i.active);
      const current = live.filter(
        (i) =>
          (key !== "task" || i.status !== "Done") &&
          (key !== "project" || i.status === "Doing") &&
          (key !== "clip" || i.status !== "read"),
      );
      const count = (rule: (i: Item) => unknown, list = current) =>
        list.filter(rule).length;
      const hints: Record<string, string> = {
        task: `逾期 ${count((i) => i.overdue)} · 错过安排 ${count((i) => i.missed)}`,
        note: `期间新增 ${count((i) => i.create, rows)} · 编辑 ${count((i) => i.save, rows)}`,
        project: `共 ${live.length} 个 · 已完成 ${count((i) => i.status === "Done", live)}`,
        area: `尚无关联 ${count((i) => !i.total)}`,
        clip: `未读 ${count((i) => i.status === "unread")} · 在读 ${count((i) => i.status === "reading")}`,
      };
      cards.push({
        kind: key,
        name: overviewNames[key],
        items: current,
        hint: hints[key],
        tone: kindTone[key],
        icon: kindIcon[key],
      });
    }
    return cards;
  }
  if (kind === "time") return cards;
  const created = items.filter((i) => i.create);
  metric("期间新增", created, { tone: kindTone[kind], icon: "plus" });
  if (kind === "task") {
    const done = items.filter((i) => i.complete);
    const dated = done.filter((i) => i.on_time != null);
    const timely = dated.filter((i) => i.on_time).length;
    const count = done.reduce((s, i) => s + i.complete!.length, 0);
    metric("期间完成", done, {
      hint: count + " 次完成记录",
      tone: "teal",
      icon: "check",
    });
    metric("完成占新增", done, {
      value: ratio(done.length, created.length),
      hint: done.length + " / " + created.length,
      ratio: share(done.length, created.length),
      tone: "violet",
    });
    metric("准时率", dated, {
      value: ratio(timely, dated.length),
      hint: dated.length + " 项有截止时间",
      ratio: share(timely, dated.length),
      tone: "teal",
    });
    metric(
      "当前逾期",
      active.filter((i) => i.overdue),
      { tone: "rose", icon: "history" },
    );
    metric(
      "错过安排",
      active.filter((i) => i.missed),
      { tone: "amber", icon: "calendar" },
    );
  } else if (kind === "note") {
    metric(
      "期间编辑",
      items.filter((i) => i.save),
      { tone: "blue", icon: "edit" },
    );
    metric("当前笔记", active, { tone: "slate", icon: "book" });
    [...new Set(created.map((i) => i.status))].forEach((status, n) =>
      metric(
        "新增 · " + status,
        created.filter((i) => i.status === status),
        { group: "type", status, tone: typeTones[n % typeTones.length] },
      ),
    );
  } else if (kind === "area") {
    metric("当前领域", active, { tone: "amber", icon: "half" });
    metric(
      "尚无关联",
      active.filter((i) => !i.total),
      { tone: "slate", icon: "link" },
    );
  } else if (kind === "clip") {
    metric(
      "期间标读",
      items.filter((i) => i.read),
      { tone: "teal", icon: "check" },
    );
    metric(
      "已提炼笔记",
      active.filter((i) => i.derived),
      { tone: "violet", icon: "spark" },
    );
  } else if (kind === "project") {
    const sized = active.filter((i) => i.total);
    const total = sized.reduce((s, i) => s + (i.total || 0), 0);
    const done = sized.reduce((s, i) => s + (i.done || 0), 0);
    metric("任务完成度", sized, {
      value: ratio(done, total),
      hint: done + " / " + total + " 项任务",
      ratio: share(done, total),
      tone: "teal",
    });
    metric(
      "尚无任务",
      active.filter((i) => !i.total),
      { tone: "amber", icon: "layers" },
    );
  }
  if (!["area", "note"].includes(kind))
    for (const status of [...new Set(active.map((i) => i.status))].sort(
      (a, b) => rank(a) - rank(b),
    ))
      metric(
        "当前 · " + label(status),
        active.filter((i) => i.status === status),
        { group: "status", status, tone: statusTone[status] ?? "slate" },
      );
  return cards;
}

function countBy(items: Item[], action: Action, unit: string, keys: string[]) {
  const map = new Map(keys.map((k) => [k, new Set<Item>()]));
  for (const item of items)
    for (const day of item[action] || [])
      map.get(unit === "day" ? day : normalizePlanDate(unit, day))?.add(item);
  return map;
}
type Line = { kind?: string; action: Action; name: string; tone: Tone };
const trends: Record<string, { title: string; lines: Line[] }> = {
  all: {
    title: "近期动态",
    lines: [
      { kind: "task", action: "complete", name: "完成任务", tone: "teal" },
      { kind: "note", action: "create", name: "新增笔记", tone: "violet" },
      { kind: "note", action: "save", name: "编辑笔记", tone: "blue" },
    ],
  },
  task: {
    title: "新增与完成",
    lines: [
      { action: "create", name: "新增", tone: "blue" },
      { action: "complete", name: "完成", tone: "teal" },
    ],
  },
  note: {
    title: "新增与编辑",
    lines: [
      { action: "create", name: "新增", tone: "violet" },
      { action: "save", name: "编辑", tone: "blue" },
    ],
  },
  clip: {
    title: "新增与标读",
    lines: [
      { action: "create", name: "新增", tone: "rose" },
      { action: "read", name: "标读", tone: "teal" },
    ],
  },
  project: {
    title: "新增项目",
    lines: [{ action: "create", name: "新增项目", tone: "teal" }],
  },
  area: {
    title: "新增领域",
    lines: [{ action: "create", name: "新增领域", tone: "amber" }],
  },
};

function Trend({
  report,
  kind,
  now,
  period,
  current,
  select,
  span,
  index,
}: {
  report: Report;
  kind: string;
  now: string;
  period: string;
  current?: Metric;
  select: (m: Metric) => void;
  span: 1 | 2 | 3;
  index: number;
}) {
  const { title, lines } = trends[kind];
  const { list, unit, unitName, maps, totals } = useMemo(() => {
    const buckets = reportBuckets(report.start, report.end);
    const keys = buckets.list.map((b) => b.key);
    const source = (line: Line) => report.groups[line.kind ?? kind] || [];
    return {
      ...buckets,
      maps: lines.map((line) =>
        countBy(source(line), line.action, buckets.unit, keys),
      ),
      totals: lines.map((line) =>
        source(line).filter((item) => item[line.action]?.length),
      ),
    };
  }, [report, kind, lines]);
  const todayKey = normalizePlanDate(unit, now);
  const bins: Bin[] = list.map((b) => ({
    key: b.key,
    label: b.label,
    title: b.title,
    values: maps.map((m) => m.get(b.key)!.size),
    current: b.key === todayKey,
  }));
  const binName = (i: number, s: number) =>
    list[i].title + " · " + lines[s].name;
  const lineName = (s: number) => period + " · " + lines[s].name;
  const chosen = lines.findIndex((_, s) => current?.name === lineName(s));
  return (
    <Insight
      title={title}
      note={"按" + unitName + " · " + period}
      icon="chart"
      tone={kindTone[kind] ?? "blue"}
      span={span}
      index={index}
    >
      <BarChart
        label={title}
        bins={bins}
        series={lines}
        onSelect={(i, s) =>
          select({
            kind: lines[s].kind ?? kind,
            name: binName(i, s),
            items: [...maps[s].get(list[i].key)!],
          })
        }
        isSelected={(i, s) => current?.name === binName(i, s)}
        legend={
          lines.length > 1 && (
            <Legend
              items={lines.map((line, s) => ({
                key: String(s),
                name: line.name,
                tone: line.tone,
                value: totals[s].length,
              }))}
              selected={chosen < 0 ? undefined : String(chosen)}
              onSelect={(key) =>
                select({
                  kind: lines[+key].kind ?? kind,
                  name: lineName(+key),
                  items: totals[+key],
                })
              }
            />
          )
        }
      />
    </Insight>
  );
}

function Composition({
  report,
  kind,
  cards,
  current,
  select,
  index,
}: {
  report: Report;
  kind: string;
  cards: Metric[];
  current?: Metric;
  select: (m: Metric) => void;
  index: number;
}) {
  let parts: Metric[];
  if (kind === "all") {
    const tasks = (report.groups.task || []).filter((i) => i.active);
    parts = [...new Set(tasks.map((i) => i.status))]
      .sort((a, b) => rank(a) - rank(b))
      .map((status) => ({
        kind: "task",
        name: "任务 · " + label(status),
        status,
        tone: statusTone[status] ?? "slate",
        items: tasks.filter((i) => i.status === status),
      }));
  } else
    parts = cards.filter(
      (c) => c.group === (kind === "note" ? "type" : "status"),
    );
  const total = parts.reduce((s, p) => s + p.items.length, 0);
  const of = (status: string) =>
    parts.find((p) => p.status === status)?.items.length || 0;
  const center =
    kind === "all" || kind === "task"
      ? {
          value: ratio(of("Done"), total),
          sub: "已完成",
          title: kind === "all" ? "任务构成" : "当前状态",
        }
      : kind === "clip"
        ? { value: ratio(of("read"), total), sub: "已读", title: "阅读状态" }
        : kind === "note"
          ? { value: String(total), sub: "篇新增", title: "新增类型" }
          : {
              value: String(total),
              sub: "个" + sections[kind as "project"],
              title: "项目状态",
            };
  const segments: Segment[] = parts.map((p) => ({
    key: p.name,
    name: p.status ? (kind === "note" ? p.status : label(p.status)) : p.name,
    value: p.items.length,
    tone: p.tone ?? "slate",
  }));
  return (
    <Insight
      title={center.title}
      icon={kind === "note" ? "book" : "half"}
      tone={kindTone[kind] ?? "blue"}
      index={index}
      span={1}
    >
      {total ? (
        <Donut
          label={center.title}
          segments={segments}
          center={center.value}
          sub={center.sub}
          isSelected={(key) => current?.name === key}
          onSelect={(key) => select(parts.find((p) => p.name === key)!)}
        />
      ) : (
        <p className="chart-note">
          {kind === "note" ? "期间没有新增笔记" : "暂无记录"}
        </p>
      )}
    </Insight>
  );
}

function projectRows(items: Item[], limit: number) {
  const progress = (i: Item) => (i.total ? (i.done || 0) / i.total : -1);
  return items
    .filter((i) => i.active)
    .sort(
      (a, b) =>
        rank(a.status) - rank(b.status) ||
        progress(b) - progress(a) ||
        a.title.localeCompare(b.title, "zh-CN"),
    )
    .slice(0, limit)
    .map((p) => ({
      key: p.id,
      label: p.title,
      title: p.title,
      sub: label(p.status),
      value: p.done || 0,
      max: p.total || 0,
      display: p.total ? `${p.done || 0} / ${p.total}` : "无任务",
      tone: statusTone[p.status] ?? "slate",
      to: url("project", p.id),
    }));
}
function areaRows(items: Item[], limit: number) {
  return items
    .filter((i) => i.active)
    .sort((a, b) => (b.total || 0) - (a.total || 0))
    .slice(0, limit)
    .map((a) => ({
      key: a.id,
      label: a.title,
      title: a.title,
      sub: "直接 " + (a.direct || 0),
      value: a.total || 0,
      display: (a.total || 0) + " 项",
      tone: "amber" as Tone,
      to: url("area", a.id),
    }));
}

function Details({
  current,
  limit,
  more,
  index,
}: {
  current: Metric;
  limit: number;
  more: () => void;
  index: number;
}) {
  const left = current.items.length - limit;
  return (
    <Insight
      title={<span aria-live="polite">{current.name}</span>}
      span={3}
      index={index}
      label="统计明细"
      className="report-details"
      action={<span className="count-pill">{current.items.length} 项</span>}
    >
      <div className="detail-rows" key={current.name}>
        {current.items.length === 0 && (
          <p className="chart-note">没有符合条件的记录</p>
        )}
        {current.items.slice(0, limit).map((i, n) => (
          <Link
            key={i.id}
            to={url(current.kind, i.id)}
            className="fade-in"
            style={
              { animationDelay: Math.min(n, 12) * 18 + "ms" } as CSSProperties
            }
          >
            <i
              className="detail-dot"
              data-tone={
                current.kind === "note"
                  ? "violet"
                  : current.kind === "area"
                    ? "amber"
                    : (statusTone[i.status] ?? "slate")
              }
              aria-hidden="true"
            />
            <span className="detail-title">{i.title}</span>
            {current.kind === "project" && !!i.total && (
              <Meter
                value={i.done || 0}
                max={i.total}
                tone={statusTone[i.status] ?? "teal"}
              />
            )}
            <small>
              {current.kind === "project"
                ? i.total
                  ? i.done + " / " + i.total
                  : "无任务"
                : current.kind === "area"
                  ? "直接 " + i.direct + " · 展开 " + i.total
                  : label(i.status)}
              {i.complete?.length
                ? " · " +
                  (i.status === "Done" ? "完成 " : "曾完成 ") +
                  i.complete.length +
                  " 次"
                : null}
            </small>
          </Link>
        ))}
        {left > 0 && (
          <button className="secondary detail-more" onClick={more}>
            显示更多 · 还有 {left} 项
          </button>
        )}
      </div>
    </Insight>
  );
}

export function reportRanges(now: string) {
  const last = shiftPlanDate("day", normalizePlanDate("month", now), -1);
  return [
    { key: "1", label: "今天", start: now, end: now },
    ...[7, 30, 90, 180, 365].map((days) => ({
      key: String(days),
      label: `近 ${days} 天`,
      start: shiftPlanDate("day", now, 1 - days),
      end: now,
    })),
    {
      key: "week",
      label: "本周",
      start: normalizePlanDate("week", now),
      end: now,
    },
    {
      key: "month",
      label: "本月",
      start: normalizePlanDate("month", now),
      end: now,
    },
    {
      key: "last",
      label: "上月",
      start: normalizePlanDate("month", last),
      end: last,
    },
    {
      key: "year",
      label: "今年",
      start: normalizePlanDate("year", now),
      end: now,
    },
  ];
}

export default function Reports() {
  const { data } = useLibrary();
  const [params, setParams] = useSearchParams();
  const now = useLibraryDay(data?.preferences.timezone);
  const categories = Object.entries(sections).filter(([key]) =>
    key === "clip"
      ? capabilities()?.clips_enabled
      : key === "area" || key === "project"
        ? capabilities()?.projects_enabled
        : true,
  );
  const kind =
    categories.find(([key]) => key === params.get("tab"))?.[0] || "all";
  const time = kind === "time";
  const ranges = reportRanges(now);
  const requested = ranges.find((r) => r.key === params.get("range"));
  const end = params.get("end") || requested?.end || now;
  const start =
    params.get("start") ||
    (!params.has("end") && requested
      ? requested.start
      : shiftPlanDate("day", end, -6));
  const matching = ranges.filter((r) => r.start === start && r.end === end);
  const preset =
    matching.find((r) => r.key === params.get("range")) || matching[0];
  const [custom, customize] = useState(false);
  const [report, set] = useState<Report>();
  const [error, fail] = useState("");
  const [attempt, retry] = useState(0);
  const [selected, select] = useState<Metric>();
  const [limit, show] = useState(30);
  const [from, changeFrom] = useState(start),
    [until, changeUntil] = useState(end);
  const enabled = capabilities()?.reports_enabled;
  useEffect(() => {
    changeFrom(start);
    changeUntil(end);
    if (!enabled) return;
    const controller = new AbortController();
    fail("");
    set(undefined);
    api<Report>(
      (time ? "/reports/time?" : "/reports?") +
        new URLSearchParams({ start, end }),
      {
        signal: controller.signal,
      },
    )
      .then((r) => {
        if (!controller.signal.aborted) set(r);
      })
      .catch(() => {
        if (!controller.signal.aborted)
          fail("无法读取报表，请检查时间范围和连接。");
      });
    return () => controller.abort();
  }, [start, end, attempt, enabled, time]);
  useEffect(() => {
    select(undefined);
    show(30);
  }, [kind, report]);
  function range(start: string, end: string, key = "custom") {
    customize(false);
    setParams({
      ...Object.fromEntries(params),
      tab: kind,
      range: key,
      start,
      end,
    });
  }
  function toggleDates(open: boolean) {
    customize(open);
    changeFrom(start);
    changeUntil(end);
  }
  function openTab(key: string) {
    toggleDates(false);
    const next = new URLSearchParams(params);
    next.set("tab", key);
    if (key !== "time") next.delete("view");
    setParams(next);
  }
  const cards = useMemo(
    () => (report ? metrics(report, kind) : []),
    [report, kind],
  );
  if (!enabled)
    return (
      <div className="reports">
        <section className="insight report-off">
          <h2>报表已停用</h2>
          <p>
            在 <Link to="/settings/features">功能管理</Link>{" "}
            中开启后，可以查看任务、笔记和项目的统计。
          </p>
        </section>
      </div>
    );
  const headline = cards.filter((c) => !c.group);
  const current = selected || cards[0];
  const rangeText =
    start.replaceAll("-", "/") +
    (start === end
      ? ""
      : " – " +
        (start.slice(0, 4) === end.slice(0, 4) ? end.slice(5) : end).replaceAll(
          "-",
          "/",
        ));
  const period = preset?.label ?? rangeText;
  const projectsOn = !!capabilities()?.projects_enabled;
  // 总览的指标是当前状态，近期动态图仍按区间统计，所以同样提示历史范围。
  const notices = [
    kind !== "time" &&
      report &&
      (!report.history_since || report.history_since > start) &&
      "所选区间早于可核对的事件记录，历史统计可能不完整。",
    report?.unavailable
      ? report.unavailable + " 条事件的原件已不可用，未列入明细。"
      : "",
  ].filter(Boolean) as string[];
  const chosen = (m: Metric) => {
    select(m);
    show(30);
    // 鼠标和键盘用户可连续切换指标。触屏点选时，才将屏幕外的明细移入视野。
    if (!window.matchMedia("(pointer: coarse)").matches) return;
    requestAnimationFrame(() => {
      const details = document.querySelector<HTMLElement>(".report-details");
      if (
        details &&
        details.getBoundingClientRect().top > window.innerHeight - 100
      )
        details.scrollIntoView({ block: "start" });
    });
  };
  const common = { report: report!, kind, current, select: chosen };
  let order = 0;
  return (
    <div className="reports">
      <div className="page-head">
        <h1>报表与复盘</h1>
        <div className="action-row">
          {capabilities()?.period_enabled && <PeriodButton day={end} />}
          <button
            className="icon-btn"
            title="刷新报表"
            aria-label="刷新报表"
            onClick={() => retry((a) => a + 1)}
          >
            <Icon name="refresh" />
          </button>
        </div>
      </div>
      <nav aria-label="报表分类" className="report-tabs">
        {categories.map(([key, name]) => (
          <button
            className="report-tab"
            key={key}
            aria-pressed={key === kind}
            onClick={() => openTab(key)}
          >
            {name}
          </button>
        ))}
      </nav>
      <div className="report-toolbar">
        <select
          className="form-input"
          aria-label="统计范围"
          value={
            custom || params.get("range") === "custom"
              ? "custom"
              : (preset?.key ?? "custom")
          }
          onChange={(e) => {
            const option = ranges.find((r) => r.key === e.target.value);
            if (option) range(option.start, option.end, option.key);
            else toggleDates(true);
          }}
        >
          {ranges.map((r) => (
            <option key={r.key} value={r.key}>
              {r.label}
            </option>
          ))}
          <option value="custom">自定义</option>
        </select>
        <button
          className="text-button"
          aria-label="修改日期范围"
          aria-expanded={custom}
          onClick={() => toggleDates(!custom)}
        >
          <Icon name="calendar" />
          {rangeText}
        </button>
        {report && (
          <small
            title={report.timezone + " · 快照 " + report.version}
            aria-label={report.timezone + " · 快照 " + report.version}
          >
            截至{" "}
            {new Date(report.as_of).toLocaleString("zh-CN", {
              timeZone: report.timezone,
              month: "numeric",
              day: "numeric",
              hour: "2-digit",
              minute: "2-digit",
              hourCycle: "h23",
            })}
          </small>
        )}
      </div>
      {custom && (
        <form
          className="report-range fade-in"
          onSubmit={(e) => {
            e.preventDefault();
            range(from, until);
          }}
        >
          <label>
            开始日期
            <input
              required
              type="date"
              min="1000-01-01"
              max={now}
              value={from}
              onChange={(e) => changeFrom(e.target.value)}
            />
          </label>
          <label>
            结束日期
            <input
              required
              type="date"
              min={from}
              max={now}
              value={until}
              onChange={(e) => changeUntil(e.target.value)}
            />
          </label>
          <button
            type="button"
            className="secondary"
            onClick={() => toggleDates(false)}
          >
            取消
          </button>
          <button className="primary">查询</button>
        </form>
      )}
      {error ? (
        <div className="error-message" role="alert">
          {error}
          <button className="text-button" onClick={() => retry((a) => a + 1)}>
            重试
          </button>
        </div>
      ) : !report ? (
        <div className="report-loading" role="status">
          <span className="sr">正在汇总…</span>
          <div className="kpis" style={{ "--cols": 5 } as CSSProperties}>
            {[0, 1, 2, 3, 4].map((i) => (
              <div key={i} className="kpi report-skeleton" />
            ))}
          </div>
          <div className="insights">
            <div className="insight report-skeleton tall" data-span="2" />
            <div className="insight report-skeleton tall" />
          </div>
        </div>
      ) : kind === "time" ? (
        report.time && (
          <TimeReport
            key={data?.preferences.settingsScope}
            data={report.time}
            today={now}
            start={start}
            end={end}
          />
        )
      ) : (
        <div className="report-body" key={kind}>
          {notices.map((n) => (
            <p key={n} className="report-notice">
              <Icon name="history" />
              {n}
            </p>
          ))}
          {kind === "all" && <h2 className="report-caption">当前概况</h2>}
          <div
            className="kpis"
            style={
              {
                "--cols": Math.max(3, Math.min(6, headline.length)),
              } as CSSProperties
            }
          >
            {headline.map((c, i) => (
              <Kpi
                key={c.name}
                index={i}
                label={c.name}
                value={c.value ?? c.items.length}
                hint={c.hint}
                icon={c.icon}
                tone={c.tone}
                ring={c.ratio}
                pressed={current?.name === c.name}
                onClick={() => chosen(c)}
              />
            ))}
          </div>
          <div className="insights">
            {kind === "area" ? (
              <Insight
                title="关联规模"
                note="按直接与展开关联计数"
                icon="half"
                tone="amber"
                span={2}
                index={order++}
              >
                <HBars
                  label="关联规模"
                  rows={areaRows(report.groups.area || [], 12)}
                  empty="还没有领域"
                />
              </Insight>
            ) : kind === "project" ? (
              <Insight
                title="项目进度"
                note="按状态和完成比例排列"
                icon="layers"
                tone="teal"
                span={2}
                index={order++}
              >
                <HBars
                  label="项目进度"
                  rows={projectRows(report.groups.project || [], 12)}
                  empty="还没有项目"
                />
              </Insight>
            ) : (
              <Trend
                {...common}
                now={now}
                period={period}
                span={2}
                index={order++}
              />
            )}
            {kind === "area" ? (
              <Trend
                {...common}
                now={now}
                period={period}
                span={1}
                index={order++}
              />
            ) : (
              <Composition {...common} cards={cards} index={order++} />
            )}
            {kind === "project" && (
              <Trend
                {...common}
                now={now}
                period={period}
                span={3}
                index={order++}
              />
            )}
            {kind === "all" && projectsOn && (
              <>
                <Insight
                  title="项目进度"
                  icon="layers"
                  tone="teal"
                  span={2}
                  index={order++}
                  action={
                    <button
                      className="text-button"
                      onClick={() => openTab("project")}
                    >
                      全部项目 <Icon name="arrow" />
                    </button>
                  }
                >
                  <HBars
                    label="项目进度"
                    rows={projectRows(report.groups.project || [], 6)}
                    empty="还没有项目"
                  />
                </Insight>
                <Insight
                  title="领域关联"
                  icon="half"
                  tone="amber"
                  span={1}
                  index={order++}
                  action={
                    <button
                      className="text-button"
                      onClick={() => openTab("area")}
                    >
                      全部领域 <Icon name="arrow" />
                    </button>
                  }
                >
                  <HBars
                    label="领域关联"
                    rows={areaRows(report.groups.area || [], 6)}
                    empty="还没有领域"
                  />
                </Insight>
              </>
            )}
            {current && (
              <Details
                current={current}
                limit={limit}
                more={() => show(limit + 30)}
                index={order++}
              />
            )}
          </div>
        </div>
      )}
    </div>
  );
}

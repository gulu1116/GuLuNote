import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api, capabilities } from "../data/server";
import { useLibrary } from "../data/context";
import { today } from "../data/types";
import { normalizePlanDate, shiftPlanDate } from "../lib/domain";
import { Icon } from "../components/Primitives";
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
};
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
function metrics(report: Report, kind: string) {
  const cards: Metric[] = [];
  const items = report.groups[kind] || [];
  const active = items.filter((i) => i.active);
  function metric(name: string, rows: Item[], value?: string, hint?: string) {
    cards.push({ name, kind, items: rows, value, hint });
  }
  if (kind === "all") {
    for (const [key, rows] of Object.entries(report.groups)) {
      const current = rows.filter(
        (i) =>
          i.active &&
          (key !== "task" || i.status !== "Done") &&
          (key !== "project" || i.status === "Doing") &&
          (key !== "clip" || i.status !== "read"),
      );
      cards.push({
        kind: key,
        name: (
          {
            task: "未完成任务",
            note: "活动笔记",
            clip: "未读与在读",
            project: "进行中项目",
            area: "未归档领域",
          } as Record<string, string>
        )[key],
        items: current,
      });
    }
    return cards;
  }
  if (kind === "time") return cards;
  const created = items.filter((i) => i.create);
  metric("期间新增", created);
  if (kind === "task") {
    const done = items.filter((i) => i.complete);
    const dated = done.filter((i) => i.on_time != null);
    const count = done.reduce((s, i) => s + i.complete!.length, 0);
    metric("期间完成", done, undefined, count + " 次完成记录");
    metric(
      "完成占新增",
      done,
      ratio(done.length, created.length),
      done.length + " / " + created.length,
    );
    metric(
      "准时率",
      dated,
      ratio(dated.filter((i) => i.on_time).length, dated.length),
      dated.length + " 项有截止时间",
    );
    metric(
      "当前逾期",
      active.filter((i) => i.overdue),
    );
    metric(
      "错过安排",
      active.filter((i) => i.missed),
    );
  } else if (kind === "note") {
    metric(
      "期间编辑",
      items.filter((i) => i.save),
    );
    metric("当前笔记", active);
    for (const status of new Set(created.map((i) => i.status)))
      metric(
        "新增 · " + status,
        created.filter((i) => i.status === status),
      );
  } else if (kind === "area") {
    metric("当前领域", active);
    metric(
      "尚无关联",
      active.filter((i) => !i.total),
    );
  } else if (kind === "clip") {
    metric(
      "期间标读",
      items.filter((i) => i.read),
    );
    metric(
      "已提炼笔记",
      active.filter((i) => i.derived),
    );
  }
  if (!["area", "note"].includes(kind))
    for (const status of new Set(active.map((i) => i.status)))
      metric(
        "当前 · " + (statuses[status] || status),
        active.filter((i) => i.status === status),
      );
  return cards;
}

function Trend({
  items,
  kind,
  report,
  select,
}: {
  items: Item[];
  kind: string;
  report: Report;
  select: (v: Metric) => void;
}) {
  const days =
    (Date.parse(report.end) - Date.parse(report.start)) / 86400000 + 1;
  const unit = days > 100 ? "month" : days > 21 ? "week" : "day";
  const buckets = new Map<string, Set<Item>>();
  for (
    let d = normalizePlanDate(unit, report.start);
    d && d <= report.end;
    d = shiftPlanDate(unit, d, 1)
  )
    buckets.set(d, new Set());
  const action = kind === "task" ? "complete" : "create";
  for (const item of items)
    for (const day of item[action] || [])
      buckets.get(normalizePlanDate(unit, day))?.add(item);
  const max = Math.max(1, ...Array.from(buckets.values(), (v) => v.size));
  const label =
    kind === "task"
      ? "完成任务"
      : "新增" + sections[kind as keyof typeof sections];
  return (
    <section className="report-plot">
      <h2>
        {label} · 按{{ month: "月", week: "周", day: "日" }[unit]}
      </h2>
      <div>
        {Array.from(buckets, ([key, b]) => {
          const first = key < report.start ? report.start : key;
          const end = shiftPlanDate("day", shiftPlanDate(unit, key, 1), -1);
          const range =
            unit === "day"
              ? key
              : first + " 至 " + (end > report.end ? report.end : end);
          return (
            <button
              key={key}
              className="trend-bin"
              title={range}
              aria-label={range + " " + label + " " + b.size}
              onClick={() =>
                select({ kind, name: range + " · " + label, items: [...b] })
              }
            >
              {b.size}
              <span style={{ height: Math.max(2, (b.size * 85) / max) }} />
              {unit === "day" ? (
                <time dateTime={key}>
                  <small>{key.slice(5, 8)}</small>
                  {key.slice(8)}
                </time>
              ) : unit === "month" ? (
                key.slice(0, 7)
              ) : (
                first.slice(5)
              )}
            </button>
          );
        })}
      </div>
    </section>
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
  const now = today(data?.preferences.timezone);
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
  const end = params.get("end") || now,
    start = params.get("start") || shiftPlanDate("day", now, -6);
  const ranges = reportRanges(now);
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
  if (!enabled)
    return (
      <p>
        报表已停用。<Link to="/settings/features">功能管理</Link>
      </p>
    );
  const cards = report ? metrics(report, kind) : [];
  const current = selected || cards[0];
  return (
    <div className="reports">
      <div className="page-head">
        <h1>报表与复盘</h1>
        <div className="action-row">
          {capabilities()?.period_enabled && (
            <PeriodButton day={kind === "all" ? now : end} />
          )}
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
      <nav aria-label="报表分类">
        {categories.map(([key, label]) => (
          <button
            className="report-tab"
            key={key}
            aria-pressed={key === kind}
            onClick={() => {
              toggleDates(false);
              const next = new URLSearchParams(params);
              next.set("tab", key);
              if (key !== "time") next.delete("view");
              setParams(next);
            }}
          >
            {label}
          </button>
        ))}
      </nav>
      <div className="report-toolbar">
        {kind === "all" ? (
          <strong>当前概况</strong>
        ) : (
          <>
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
              {start.replaceAll("-", "/")}
              {start !== end &&
                " – " +
                  (end.slice(0, 4) === start.slice(0, 4)
                    ? end.slice(5)
                    : end
                  ).replaceAll("-", "/")}
            </button>
          </>
        )}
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
      {kind !== "all" && custom && (
        <form
          className="report-range"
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
        <p role="alert">{error}</p>
      ) : !report ? (
        <p role="status">正在汇总…</p>
      ) : (
        <>
          {kind === "time" ? (
            report.time && (
              <TimeReport
                data={report.time}
                today={now}
                start={start}
                end={end}
              />
            )
          ) : (
            <>
              {kind !== "all" &&
                (!report.history_since || report.history_since > start) && (
                  <p>所选区间早于可核对的事件记录，历史统计可能不完整。</p>
                )}
              {!!report.unavailable && (
                <p>{report.unavailable} 条事件的原件已不可用，未列入明细。</p>
              )}
              <div className="report-cards">
                {cards.map((c) => (
                  <button
                    key={c.name}
                    aria-pressed={current?.name === c.name}
                    onClick={() => {
                      select(c);
                      show(30);
                    }}
                  >
                    {c.name}
                    <strong>{c.value ?? c.items.length}</strong>
                    {c.hint && <small>{c.hint}</small>}
                  </button>
                ))}
              </div>
              {report.groups[kind] && (
                <Trend
                  items={report.groups[kind]}
                  report={report}
                  kind={kind}
                  select={select}
                />
              )}
              {current && (
                <section className="report-details" aria-label="统计明细">
                  <h2>{current.name}</h2>
                  {current.items.length === 0 && <p>没有符合条件的记录</p>}
                  {current.items.slice(0, limit).map((i) => (
                    <Link key={i.id} to={url(current.kind, i.id)}>
                      <span>{i.title}</span>
                      <small>
                        {current.kind === "project"
                          ? i.total
                            ? i.done + " / " + i.total
                            : "无任务"
                          : current.kind === "area"
                            ? "直接 " + i.direct + " · 展开 " + i.total
                            : statuses[i.status] || i.status}
                        {i.complete?.length
                          ? " · " +
                            (i.status === "Done" ? "完成 " : "曾完成 ") +
                            i.complete.length +
                            " 次"
                          : null}
                      </small>
                    </Link>
                  ))}
                  {current.items.length > limit && (
                    <button
                      className="text-button"
                      onClick={() => show(limit + 30)}
                    >
                      显示更多
                    </button>
                  )}
                </section>
              )}
            </>
          )}
        </>
      )}
    </div>
  );
}

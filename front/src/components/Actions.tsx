import { AnchoredMenu, CardIcon, Icon } from "./Primitives";
import { ask } from "../lib/confirm";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { useLibrary } from "../data/context";
import { api, libraryScope, capabilities } from "../data/session";
import { readTask, type TaskCommand } from "../data/tasks";
import { sameScope } from "../data/operations";
import { type Task, today } from "../data/types";
import {
  dayOf,
  endOf,
  inZone,
  localFacts,
  normalizeTask,
  offsets,
  timingError,
} from "../lib/task-time";
import { CreateTask, newTask, confirmSchedule } from "./Timing";
import { displayPlanLabel } from "../lib/domain";
import { FirstSource } from "./TaskSources";

const groups = {
  overdue: "已逾期",
  ending: "今日到期或进行中",
  starting: "今日安排",
  missed: "错过安排",
  reschedule: "待重排目标",
  unplanned: "未安排",
};
type Group = keyof typeof groups;
/** 工作台标题使用的今日概况。 */
export type ActionSummary = { total: number; done: number; overdue: number };
type Page = {
  items: Task[];
  total: number;
  done: number;
  next_cursor?: string;
};
type Snapshot = {
  total: number;
  done: number;
  overdue: number;
  missed: number;
  unplanned: number;
  reschedule: number;
  today: string;
  timezone: string;
  as_of: string;
  items?: Task[];
  groups: Partial<Record<Group, Page>>;
};
const defaults = "Doing,Todo,Done";
const stateLabels = { Doing: "进行中", Todo: "待处理", Done: "已完成" };
const cache = new Map<string, Snapshot>();
const stateKey = () => "gulunote.action-states." + libraryScope();
function storedStates() {
  try {
    return localStorage.getItem(stateKey()) ?? defaults;
  } catch {
    return defaults;
  }
}

export function TaskTime({
  task: t,
  base,
  compact = false,
}: {
  task: Task;
  base: string;
  compact?: boolean;
}) {
  const f = localFacts(t, base);
  const format = (stamp: string) => {
    const day = dayOf(stamp);
    const label =
      day === base
        ? "今天"
        : day.startsWith(base.slice(0, 4))
          ? day.slice(5).replace("-", "/")
          : day;
    return [label, stamp.slice(11, 16)].filter(Boolean).join(" ");
  };
  const end = endOf(t);
  const detail = [
    t.taskType === "schedule" && "日程",
    !compact && !t.done && t.status === "Todo" && stateLabels.Todo,
    t.priority === "high" ? "高优先级" : t.priority === "low" ? "低优先级" : "",
    t.startAt &&
    end &&
    dayOf(end) === dayOf(t.startAt) &&
    end.length > 10 &&
    t.startAt.length > 10
      ? format(t.startAt) + " – " + end.slice(11, 16)
      : [t.startAt && "开始 " + format(t.startAt), end && "截止 " + format(end)]
          .filter(Boolean)
          .join(" · "),
    t.period === "day"
      ? "安排 " + format(t.date)
      : t.period !== "none" && displayPlanLabel(t.period, t.date),
    f.unplanned && "未安排",
  ]
    .filter(Boolean)
    .join(" · ");
  return (
    <small>
      {detail}{" "}
      {!t.done && f.conflict && (
        <span className="action-warning">安排晚于截止</span>
      )}
    </small>
  );
}

export function useTaskAction(inlineCompletion = false) {
  const { runTask } = useLibrary();
  const [undo, setUndo] = useState<Task>(),
    [busy, wait] = useState(false),
    [error, fail] = useState("");
  useEffect(() => {
    if (undo) {
      const timer = setTimeout(() => setUndo(undefined), 8000);
      return () => clearTimeout(timer);
    }
  }, [undo]);
  async function perform(cmd: TaskCommand) {
    if (busy) return false;
    wait(true);
    fail("");
    try {
      if (
        cmd.type === "task.patch" &&
        (cmd.archive || cmd.fields?.startAt === "") &&
        !(await confirmSchedule(cmd))
      )
        return false;
      const result = await runTask(cmd);
      if (
        (cmd.type === "task.complete" && !inlineCompletion) ||
        cmd.type === "task.patch"
      ) {
        const current = result.tasks.find((t) => t.id === cmd.task.id);
        if (current?.eventId) setUndo(current);
      } else setUndo(undefined);
      return true;
    } catch (e) {
      fail((e as Error).message + " 请核对原安排后重试。");
      return false;
    } finally {
      wait(false);
    }
  }
  const notice = (
    <>
      {error && <p role="alert">{error}</p>}
      {undo && (
        <div className="action-undo" role="status">
          已更新「{undo.title}」{" "}
          <button
            disabled={busy}
            className="text-button"
            onClick={() =>
              void perform({
                type: "task.transition",
                task: undo,
                action: "undo",
                eventId: undo.eventId,
              })
            }
          >
            撤销
          </button>
        </div>
      )}
    </>
  );
  return { busy, perform, notice, setUndo };
}

function DateMenu({ title, children }: { title: string; children: ReactNode }) {
  const [anchor, setAnchor] = useState<HTMLButtonElement>();
  return (
    <>
      <button
        className="text-button task-date-menu"
        aria-label={"改期 · " + title}
        aria-expanded={!!anchor}
        aria-haspopup="menu"
        onClick={(event) => setAnchor(anchor ? undefined : event.currentTarget)}
      >
        <Icon name="calendar" />
        改期
      </button>
      {anchor && (
        <AnchoredMenu
          anchor={anchor}
          label={"改期 · " + title}
          onClose={() => setAnchor(undefined)}
        >
          {children}
        </AnchoredMenu>
      )}
    </>
  );
}

export function Actions({
  compact = false,
  review,
  open,
  query = "",
  onSummary,
}: {
  compact?: boolean;
  review?: Group;
  open?: (t: Task) => void;
  query?: string;
  onSummary?: (summary?: ActionSummary) => void;
}) {
  const { data, mode, accessDenied } = useLibrary();
  const [split, setSplit] = useState<Task>();
  const [states, setStates] = useState(() =>
    compact ? defaults : storedStates(),
  );
  const [filters, showFilters] = useState(false);
  const selected = new Set(states.split(",").map((s) => s.trim()));
  const [limit, size] = useState(10),
    [version, refresh] = useState(0);
  const [error, fail] = useState(""),
    [loading, load] = useState(false);
  const [snapshot, show] = useState<Snapshot>();
  const scope = libraryScope(),
    zone = data!.preferences.timezone || "Asia/Shanghai";
  const term = query.trim().toLocaleLowerCase();
  const key = JSON.stringify([
    scope,
    zone,
    states,
    limit,
    compact,
    review,
    term,
  ]);
  const request = useRef(0);
  const { perform, busy, notice } = useTaskAction(states === defaults);
  const reload = () => refresh((n) => n + 1);
  function toggle(value: string) {
    try {
      localStorage.setItem(stateKey(), value);
    } catch {
      /* 本次筛选仍可用 */
    }
    setStates(value);
  }
  useEffect(() => {
    const focus = () => {
      if (!document.hidden) {
        if (!compact) setStates(storedStates());
        reload();
      }
    };
    let timer: number;
    const tick = () => {
      timer = window.setTimeout(
        () => {
          focus();
          tick();
        },
        60050 - (Date.now() % 60000),
      );
    };
    tick();
    window.addEventListener("focus", focus);
    document.addEventListener("visibilitychange", focus);
    return () => {
      clearTimeout(timer);
      window.removeEventListener("focus", focus);
      document.removeEventListener("visibilitychange", focus);
    };
  }, [compact]);
  async function fetchPage(group?: Group, cursor?: string) {
    const gen = ++request.current;
    load(true);
    const p = new URLSearchParams({ states, limit: String(limit) });
    if (term) p.set("q", term);
    if (group) p.set("group", group);
    if (cursor) p.set("cursor", cursor);
    try {
      const raw = await api(
        (compact ? "/dashboard/summary?" : "/actions/today?") + p,
      );
      if (request.current !== gen || !sameScope(data!.taskScope, raw)) return;
      const read = (r: any) => normalizeTask(readTask(r), raw.timezone);
      const next: Snapshot = {
        ...raw,
        items: raw.items?.map(read),
        groups: {},
      };
      for (const name of Object.keys(raw.groups || {}) as Group[]) {
        const page = raw.groups[name];
        const result = { ...page, items: page.items.map(read) };
        // 勾选或刷新后还原先前已展开的页数，避免第二页的事项被折回。
        const count = cache.get(key)?.groups[name]?.items.length ?? 0;
        while (!cursor && result.next_cursor && result.items.length < count) {
          p.set("group", name);
          p.set("cursor", result.next_cursor);
          const more = await api("/actions/today?" + p);
          if (request.current !== gen || !sameScope(data!.taskScope, more))
            return;
          result.items.push(...more.groups[name].items.map(read));
          result.next_cursor = more.groups[name].next_cursor;
        }
        next.groups[name] = result;
      }
      if (cursor && group && snapshot) {
        const page = next.groups[group]!;
        page.items = [...snapshot.groups[group]!.items, ...page.items];
        next.groups = { ...snapshot.groups, [group]: page };
      }
      if (cache.size >= 10) cache.delete(cache.keys().next().value!);
      cache.set(key, next);
      show(next);
      fail("");
    } catch (e) {
      if (request.current !== gen) return;
      if (cursor && (e as { status?: number }).status === 409) {
        reload();
        return;
      }
      fail((e as Error).message);
    } finally {
      if (request.current === gen) load(false);
    }
  }
  useEffect(() => {
    show(cache.get(key));
    fail("");
    if (mode === "api" && !accessDenied) void fetchPage(review);
    return () => {
      request.current++;
    };
  }, [key, version, data?.tasks, mode, accessDenied]);
  const snap = accessDenied ? undefined : snapshot;
  useEffect(() => {
    onSummary?.(
      snap
        ? { total: snap.total, done: snap.done, overdue: snap.overdue }
        : undefined,
    );
  }, [!!snap, snap?.total, snap?.done, snap?.overdue]);
  useEffect(() => () => onSummary?.(undefined), []);
  const date = snap?.today || today(zone);
  const names = review
    ? [review]
    : (["overdue", "ending", "starting"] as Group[]);
  const fallback = (snap || accessDenied ? [] : data!.tasks)
    .map((t) => normalizeTask(t, zone))
    .filter((t) => selected.has(t.done ? "Done" : t.status || "Todo"));
  const local = names.flatMap((name) =>
    fallback.filter((t) => {
      const f = localFacts({ ...t, done: false }, date);
      if (
        t.done &&
        t.completedAt &&
        dayOf(inZone(t.completedAt, zone)) !== date &&
        name === "overdue" &&
        dayOf(endOf(t)) !== date
      )
        return false;
      return name === "missed" ? f.missed : f.group === name;
    }),
  );
  const visible = Object.values(snap?.groups || {}).reduce(
    (n, g) => n + g.items.length,
    0,
  );
  const start = offsets(date + "T09:00", zone)[0];
  const matches = (task: Task) =>
    (task.title + " " + task.description).toLocaleLowerCase().includes(term);
  function row(t: Task) {
    const end = endOf(t);
    const overdue = localFacts(t, date).group === "overdue";
    const todayEnd = dayOf(end) === date;
    const disabled = busy || !!error || loading || accessDenied;
    return (
      <div
        // 修订更新时保留 DOM，详情关闭后键盘焦点仍在原事项。
        key={scope + ":" + t.id}
        className={
          (compact ? "task-item" : "planner-item") + (t.done ? " done" : "")
        }
        data-task-id={t.id}
      >
        <button
          className="check"
          disabled={disabled}
          aria-label={(t.done ? "撤销完成" : "完成") + t.title}
          aria-pressed={t.done}
          onClick={() =>
            void perform({ type: "task.complete", task: t, completed: !t.done })
          }
        >
          {t.done && <Icon name="check" />}
        </button>
        <div className="action-title">
          {open ? (
            <button className="text-button task-title" onClick={() => open(t)}>
              {t.title}
            </button>
          ) : (
            <Link to={"/planner?task=" + t.id}>{t.title}</Link>
          )}
          {(!compact || !overdue) && (
            <TaskTime task={t} base={date} compact={compact} />
          )}
          {overdue && (
            <small className="action-warning">
              {end.length === 10
                ? "已逾期 " +
                  Math.round((Date.parse(date) - Date.parse(end)) / 86400000) +
                  " 天"
                : "已逾期 " +
                  Math.max(
                    0,
                    Math.floor(
                      (Date.parse(snap?.as_of || new Date().toISOString()) -
                        Date.parse(end)) /
                        60000,
                    ),
                  ) +
                  " 分钟"}
            </small>
          )}
          <FirstSource task={t} />
        </div>
        {!compact && !t.done && (
          <DateMenu title={t.title}>
            <button
              role="menuitem"
              title="截止日期改为今天"
              disabled={disabled || todayEnd}
              onClick={() =>
                void perform({
                  type: "task.patch",
                  task: t,
                  fields: {
                    endAt: date,
                    ...(dayOf(t.startAt) > date ? { startAt: "" } : {}),
                  },
                })
              }
            >
              今天截止
            </button>
            <button
              role="menuitem"
              disabled={disabled || !start}
              onClick={async () => {
                const invalid = timingError({ ...t, startAt: start }, zone);
                if (
                  invalid &&
                  !(await ask({
                    title: "开始晚于截止",
                    message: "开始设为今天会晚于原截止时间，将同时清空截止。",
                    detail: ["取消后可以在事项详情里改期。"],
                    confirm: "清空截止并保存",
                  }))
                )
                  return;
                void perform({
                  type: "task.patch",
                  task: t,
                  fields: {
                    startAt: start,
                    ...(invalid ? { endAt: "" } : {}),
                  },
                  archive: t.period === "day" || undefined,
                });
              }}
            >
              开始设为今天
            </button>
            {review === "reschedule" && (
              <button
                role="menuitem"
                disabled={disabled}
                onClick={() => setSplit(newTask(t.title, date))}
              >
                拆出日任务，保留目标
              </button>
            )}
            <button role="menuitem" onClick={() => open?.(t)}>
              详情 / 改期
            </button>
          </DateMenu>
        )}
      </div>
    );
  }
  return (
    <section
      className={"action-board " + (compact ? "glass action-summary" : "")}
    >
      <div className="action-toolbar">
        <strong>
          {compact && <CardIcon name="calendar" tone="blue" />}
          {review ? groups[review] : "今日行动"} ·{" "}
          {snap
            ? review
              ? (snap.groups[review]?.total || 0) -
                (snap.groups[review]?.done || 0)
              : snap.total
            : "—"}
        </strong>
        {snap && (
          <small>
            {!compact &&
              !review &&
              visible < snap.total + snap.done &&
              "已展示 " + visible + " / " + (snap.total + snap.done) + " · "}
            {!review && snap.overdue > 0 && (
              <span className="action-warning">逾期 {snap.overdue}　</span>
            )}
            {selected.has("Done") && (!compact || !!snap.done) && (
              <>已完成 {review ? snap.groups[review]?.done : snap.done}</>
            )}
          </small>
        )}
        {!compact && (
          <button
            className="text-button action-filter-toggle"
            aria-expanded={filters}
            onClick={() => showFilters(!filters)}
          >
            <Icon name="filter" />
            {filters ? "收起筛选" : states === defaults ? "筛选" : "已筛选"}
          </button>
        )}
        {compact && !error && (
          <button
            className="text-button home-add"
            disabled={busy || accessDenied}
            onClick={() => setSplit(newTask("", date))}
          >
            <Icon name="plus" />
            添加事项
          </button>
        )}
        {(filters || error) && (
          <button className="text-button" onClick={reload} disabled={loading}>
            刷新
          </button>
        )}
      </div>
      {!compact && filters && (
        <div className="action-toolbar action-filters">
          <div role="group" aria-label="纳入状态" className="task-tools">
            {Object.entries(stateLabels).map(([value, label]) => (
              <label key={value}>
                <input
                  type="checkbox"
                  value={value}
                  checked={selected.has(value)}
                  disabled={selected.has(value) && selected.size === 1}
                  onChange={(e) =>
                    toggle(
                      Object.keys(stateLabels)
                        .filter((s) =>
                          s === value ? e.target.checked : selected.has(s),
                        )
                        .join(","),
                    )
                  }
                />
                {label}
              </label>
            ))}
          </div>
          <button
            className="text-button"
            disabled={states === defaults}
            onClick={() => toggle(defaults)}
          >
            恢复默认
          </button>
          <label>
            每组{" "}
            <select
              className="secondary"
              value={limit}
              onChange={(e) => size(Number(e.target.value))}
            >
              {Array.from({ length: 9 }, (_, i) => (
                <option key={i}>{10 + i * 5}</option>
              ))}
            </select>
          </label>
        </div>
      )}
      {error && (
        <p role="alert">
          加载失败。
          {snap
            ? "保留上次结果 " + inZoneStamp(snap)
            : "仅显示本机缓存，数量待核对。"}{" "}
          {error}
        </p>
      )}
      {!snap &&
        !accessDenied &&
        (error || mode === "demo" ? (
          local
            .filter(matches)
            .slice(0, compact ? 5 : local.length)
            .map(row)
        ) : (
          <p>正在读取…</p>
        ))}
      {snap &&
        (compact
          ? snap.items?.map(row)
          : names.map((name) => {
              const page = snap.groups[name];
              if (!page || !page.total) return null;
              return (
                <details key={name} open={!!page.total}>
                  <summary>
                    {groups[name]} · {page.total - page.done} 待办
                    {page.done > 0 && " · " + page.done + " 已完成"}
                  </summary>
                  {page.items.map(row)}
                  {page.next_cursor && (
                    <button
                      className="secondary"
                      disabled={loading}
                      onClick={() => void fetchPage(name, page.next_cursor)}
                    >
                      加载更多{groups[name]}（{page.items.length} / {page.total}
                      ）
                    </button>
                  )}
                </details>
              );
            }))}
      {snap &&
        (review ? !snap.groups[review]?.total : !snap.total && !snap.done) && (
          <p className="action-empty">
            {!states
              ? "状态条件为空，请恢复默认。"
              : term || states !== defaults
                ? "没有符合筛选条件的事项。"
                : review
                  ? "暂无事项。"
                  : "今天没有安排。"}
          </p>
        )}
      {split && (
        <CreateTask initial={split} close={() => setSplit(undefined)} />
      )}
      {notice}
      {snap && !review && (
        <div className="action-toolbar action-links">
          {compact && (
            <Link to="/planner">
              完整清单
              {snap.total + snap.done > (snap.items?.length || 0) &&
                " · " + (snap.total + snap.done)}
            </Link>
          )}
          {compact && capabilities()?.projects_enabled && (
            <Link to="/projects?view=today">今日项目</Link>
          )}
          {!!snap.missed && (
            <Link to="/planner?view=missed">错过安排 {snap.missed}</Link>
          )}
          {!!snap.reschedule && (
            <Link to="/planner?view=reschedule">
              待重排目标 {snap.reschedule}
            </Link>
          )}
          {!!snap.unplanned && (
            <Link to="/planner?view=long">安排待办 {snap.unplanned}</Link>
          )}
        </div>
      )}
    </section>
  );
}
function inZoneStamp(s: Snapshot) {
  return new Date(s.as_of).toLocaleString("zh-CN", { timeZone: s.timezone });
}

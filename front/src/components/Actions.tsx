import { AnchoredMenu, Icon } from "./Primitives";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { useLibrary } from "../data/context";
import { api, libraryScope, capabilities } from "../data/server";
import { readTask, sameScope, type TaskCommand } from "../data/tasks";
import { type Task, today } from "../data/types";
import {
  dayOf,
  endOf,
  labelTime,
  localFacts,
  normalizeTask,
  offsets,
  timingError,
} from "../lib/task-time";
import { CreateTask, newTask, confirmSchedule } from "./Timing";
import { FirstSource } from "./TaskSources";

const groups = {
  overdue: "已逾期",
  ending: "有计划结束",
  starting: "有计划开始",
  missed: "错过安排",
  reschedule: "待重排目标",
  unplanned: "未安排",
};
type Group = keyof typeof groups;
type Page = { items: Task[]; total: number; next_cursor?: string };
type Snapshot = {
  total: number;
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
const defaults = "Doing,Todo";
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

export function TaskTime({ task: t, base }: { task: Task; base: string }) {
  const f = localFacts(t, base);
  const detail = [
    t.taskType === "schedule" ? "日程" : "待办",
    stateLabels[t.done ? "Done" : (t.status ?? "Doing")],
    t.priority === "high" ? "高优先级" : t.priority === "low" ? "低优先级" : "",
    t.startAt && "开始 " + labelTime(t.startAt),
    t.period !== "none" && "安排 " + t.date,
    endOf(t) && "截止 " + labelTime(endOf(t)),
    f.unplanned && "未安排",
  ]
    .filter(Boolean)
    .join(" · ");
  return (
    <small>
      {detail}{" "}
      {f.conflict && <span className="action-warning">安排晚于截止</span>}
    </small>
  );
}

export function useTaskAction() {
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
      if (cmd.type === "task.complete" || cmd.type === "task.patch") {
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
}: {
  compact?: boolean;
  review?: Group;
  open?: (t: Task) => void;
  query?: string;
}) {
  const { data, mode, accessDenied } = useLibrary();
  const [split, setSplit] = useState<Task>();
  const [states, setStates] = useState(storedStates);
  const [filters, showFilters] = useState(false);
  const selected = new Set(states.split(",").map((s) => s.trim()));
  const [limit, size] = useState(10),
    [version, refresh] = useState(0);
  const [error, fail] = useState(""),
    [loading, load] = useState(false);
  const [snapshot, show] = useState<Snapshot>();
  const scope = libraryScope(),
    zone = data!.preferences.timezone || "Asia/Shanghai";
  const key = JSON.stringify([scope, zone, states, limit, compact, review]);
  const request = useRef(0);
  const { perform, busy, notice } = useTaskAction();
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
        setStates(storedStates());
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
  }, []);
  async function fetchPage(group?: Group, cursor?: string) {
    const gen = ++request.current;
    load(true);
    const p = new URLSearchParams({ states, limit: String(limit) });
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
        next.groups[name] = { ...page, items: page.items.map(read) };
      }
      if (cursor && group && snapshot) {
        const page = next.groups[group]!;
        page.items = [...snapshot.groups[group]!.items, ...page.items];
        next.groups = { ...snapshot.groups, [group]: page };
      }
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
  const date = snap?.today || today(zone);
  const names = review
    ? [review]
    : (["overdue", "ending", "starting"] as Group[]);
  const fallback = (snap || accessDenied ? [] : data!.tasks)
    .map((t) => normalizeTask(t, zone))
    .filter((t) => selected.has(t.status || "Todo"));
  const local = names.flatMap((name) =>
    fallback.filter((t) => localFacts(t, date).group === name),
  );
  const visible = Object.values(snap?.groups || {}).reduce(
    (n, g) => n + g.items.length,
    0,
  );
  const start = offsets(date + "T09:00", zone)[0];
  const term = query.trim().toLocaleLowerCase();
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
        className={compact ? "task-item" : "planner-item"}
        data-task-id={t.id}
      >
        <button
          className="check"
          disabled={disabled}
          aria-label={"完成" + t.title}
          onClick={() =>
            void perform({ type: "task.complete", task: t, completed: true })
          }
        />
        <div className="action-title">
          {open ? (
            <button className="text-button task-title" onClick={() => open(t)}>
              {t.title}
            </button>
          ) : (
            <Link to={"/planner?task=" + t.id}>{t.title}</Link>
          )}
          <TaskTime task={t} base={date} />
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
        {!compact && (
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
              onClick={() => {
                const invalid = timingError({ ...t, startAt: start }, zone);
                if (
                  invalid &&
                  !window.confirm(
                    "开始晚于截止，确认同时清空结束？取消后可从详情改期。",
                  )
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
      className={
        "action-board " + (compact ? "task-card glass action-summary" : "")
      }
    >
      <div className="action-toolbar">
        <strong>
          {review ? groups[review] : "今日行动"} ·{" "}
          {snap ? (review ? snap.groups[review]?.total : snap.total) : "—"}
        </strong>
        {!review && snap && (
          <small>
            {!compact &&
              visible < snap.total &&
              "已展示 " + visible + " / " + snap.total + " · "}
            逾期 {snap.overdue}
          </small>
        )}
        {compact && capabilities()?.projects_enabled && (
          <Link to="/projects?view=today">今日项目</Link>
        )}
        {!compact && !review && (
          <button
            className="text-button action-filter-toggle"
            aria-expanded={filters}
            onClick={() => showFilters(!filters)}
          >
            <Icon name="filter" />
            {filters ? "收起筛选" : states === defaults ? "筛选" : "已筛选"}
          </button>
        )}
        <button className="text-button" onClick={reload} disabled={loading}>
          刷新
        </button>
      </div>
      {!compact && !review && filters && (
        <div className="action-toolbar action-filters">
          <div role="group" aria-label="纳入状态" className="task-tools">
            {Object.entries(stateLabels).map(([value, label]) => (
              <label key={value}>
                <input
                  type="checkbox"
                  value={value}
                  checked={selected.has(value)}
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
                {value === "Done" && "（不计入今日）"}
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
          <details>
            <summary>显示规则</summary>
            按库日先看逾期，再看截止或覆盖今天的事项，最后看今天开始且没有截止的事项。已完成和取消的事项不计入。
          </details>
        </div>
      )}
      {error && (
        <p role="alert">
          加载失败。
          {snap
            ? "保留上次结果 " + labelTime(inZoneStamp(snap))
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
      {snap && term && (
        <small role="status" className="action-muted">
          当前已加载事项中匹配{" "}
          {Object.values(snap.groups).reduce(
            (n, group) => n + group.items.filter(matches).length,
            0,
          )}{" "}
          项
        </small>
      )}
      {snap &&
        (compact
          ? snap.items?.map(row)
          : names.map((name) => {
              const page = snap.groups[name];
              if (!page || (!review && !page.total)) return null;
              return (
                <details key={name} open={!!page.total}>
                  <summary>
                    {groups[name]} · {page.items.length}
                    {page.next_cursor && " / " + page.total}
                  </summary>
                  {page.items.filter(matches).map(row)}
                  {page.next_cursor && (
                    <button
                      className="secondary"
                      disabled={loading}
                      onClick={() => void fetchPage(name, page.next_cursor)}
                    >
                      加载更多{groups[name]}
                    </button>
                  )}
                </details>
              );
            }))}
      {snap && !review && !snap.total && (
        <p className="action-empty">
          {!selected.has("Todo") && !selected.has("Doing")
            ? "状态条件为空，请恢复默认。"
            : "今天没有安排。"}
        </p>
      )}
      {split && (
        <CreateTask initial={split} close={() => setSplit(undefined)} />
      )}
      {notice}
      {snap && !review && (
        <div className="action-toolbar action-links">
          {compact && <Link to="/planner">完整清单</Link>}
          <Link to="/planner?view=missed">错过安排 {snap.missed}</Link>
          <Link to="/planner?view=reschedule">
            待重排目标 {snap.reschedule}
          </Link>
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

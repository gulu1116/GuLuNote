import { useEffect, useRef, useState, type DragEvent } from "react";
import { Link } from "react-router-dom";
import { useLibrary } from "../data/context";
import { api } from "../data/server";
import { readTask, sameScope, taskKey } from "../data/tasks";
import type { Task } from "../data/types";
import {
  dayOf,
  endOf,
  labelTime,
  normalizeTask,
  offsets,
} from "../lib/task-time";
import { displayPlanLabel, shiftPlanDate } from "../lib/domain";
import { moveFields } from "../lib/plan-move";
import { TaskTime, useTaskAction } from "./Actions";
import { CreateTask, newTask } from "./Timing";

type Entry = Task & { position: string; ongoing: boolean; conflict: boolean };
type Cell = { items: Entry[]; total: number; next_cursor?: string };
type Snapshot = {
  days: Record<string, Cell>;
  total: number;
  start: string;
  stop: string;
  today: string;
  timezone: string;
  reschedule: number;
  conflicts: number;
  as_of: string;
};
type Intent = "arrange" | "shift" | "deadline";
type Move = {
  item: Entry;
  from: string;
  to: string;
  intent: Intent;
  current?: Entry;
};
const mime = "application/x-gulunote-calendar";

function read(row: any, zone: string): Entry {
  return {
    ...normalizeTask(readTask(row), zone),
    position: row.placement,
    ongoing: row.ongoing,
    conflict: row.time_conflict,
  };
}
function target(item: Entry, day: string): Move {
  return {
    item,
    from: day,
    to: day,
    intent:
      item.period === "day" || item.position === "deadline"
        ? "arrange"
        : "shift",
  };
}
function describe(t: Task) {
  return (
    [
      t.date && "安排 " + t.date,
      t.startAt && "开始 " + labelTime(t.startAt),
      endOf(t) && "截止 " + labelTime(endOf(t)),
    ]
      .filter(Boolean)
      .join(" · ") || "尚未排期"
  );
}

export function Planning({
  view,
  date,
  now,
  query,
  open,
  navigate,
}: {
  view: "week" | "schedule" | "future";
  date: string;
  now: string;
  query: string;
  open: (t: Task) => void;
  navigate: (d: string) => void;
}) {
  const { data, accessDenied } = useLibrary();
  const { perform, busy, notice } = useTaskAction();
  const [snapshot, show] = useState<Snapshot>(),
    [error, fail] = useState(""),
    [loading, wait] = useState(false);
  const [version, reload] = useState(0),
    [limit, size] = useState(10);
  const [adding, add] = useState(""),
    [draft, type] = useState(""),
    [creating, create] = useState<Task>();
  const [editing, edit] = useState<Move>(),
    [changed, locate] = useState("");
  const [over, highlight] = useState(""),
    [held, hold] = useState<Snapshot>();
  const drag = useRef<Move | undefined>(undefined),
    edge = useRef<number | undefined>(undefined),
    request = useRef(0),
    focus = useRef("");
  const week = view === "week";
  const unit = week ? "week" : "month";
  const anchor = view === "future" && date < now ? now : date;
  const zone = data!.preferences.timezone || "Asia/Shanghai";
  const disabled = busy || accessDenied || loading;
  const previous = shiftPlanDate(unit, anchor, -1),
    next = shiftPlanDate(unit, anchor, 1);
  const firstMonth =
    view === "future" && anchor.slice(0, 7) === now.slice(0, 7);
  const refresh = () => reload((n) => n + 1);
  async function fetchDay(day?: string, cursor?: string) {
    const id = ++request.current;
    const p = new URLSearchParams({
      view,
      anchor_date: anchor,
      limit: String(limit),
      q: query,
    });
    if (day && cursor) {
      p.set("day", day);
      p.set("cursor", cursor);
    }
    wait(true);
    try {
      const result = await api("/actions/plan?" + p);
      if (id !== request.current || !sameScope(data!.taskScope, result)) return;
      const days: Record<string, Cell> =
        day && snapshot ? { ...snapshot.days } : {};
      for (const d of Object.keys(result.days)) {
        const cell = result.days[d];
        days[d] = {
          ...cell,
          items: [
            ...(day ? days[d].items : []),
            ...cell.items.map((r: any) => read(r, result.timezone)),
          ],
        };
      }
      show({ ...result, days });
      fail("");
    } catch (e) {
      if (id !== request.current) return;
      if (cursor && (e as any).status === 409) {
        refresh();
        return;
      }
      fail((e as Error).message);
    } finally {
      if (id === request.current) wait(false);
    }
  }
  useEffect(() => {
    if (!accessDenied) void fetchDay();
    else show(undefined);
    return () => {
      request.current++;
    };
  }, [anchor, view, query, limit, data?.tasks, zone, version, accessDenied]);
  useEffect(() => {
    const tick = () => {
      if (!document.hidden && !drag.current) refresh();
    };
    const timer = setInterval(tick, 60000);
    document.addEventListener("visibilitychange", tick);
    return () => {
      clearTimeout(edge.current);
      clearInterval(timer);
      document.removeEventListener("visibilitychange", tick);
    };
  }, []);
  useEffect(() => {
    if (!snapshot || !focus.current || !snapshot.days[focus.current]) return;
    document
      .getElementById("day-" + focus.current)
      ?.scrollIntoView({ block: "center", inline: "center" });
    focus.current = "";
  }, [snapshot]);
  function go(day: string) {
    focus.current = day;
    if (day === anchor) refresh();
    else navigate(day);
  }
  function stop() {
    clearTimeout(edge.current);
    edge.current = undefined;
    drag.current = undefined;
    highlight("");
    hold(undefined);
  }
  function flip(e: DragEvent, day: string) {
    if (!drag.current || !day) return;
    e.preventDefault();
    if (edge.current !== undefined) return;
    edge.current = window.setTimeout(() => {
      if (drag.current) navigate(day);
    }, 520);
  }
  function cancel() {
    const origin = drag.current?.from;
    stop();
    if (origin && held !== snapshot) navigate(origin);
  }
  async function move(m: Move) {
    if (disabled || !m.to) return;
    const item = m.current || m.item;
    try {
      const values = moveFields(item, m.from, m.to, zone, m.intent);
      if (
        m.current &&
        !window.confirm(
          "保留最新版本的其他内容，重新应用以下排期？\n" +
            describe({ ...item, ...values }),
        )
      )
        return;
      const ok = await perform({
        type: "task.patch",
        task: item,
        fields: values,
      });
      if (ok) {
        edit(undefined);
        locate(m.to);
        fail("");
        return;
      }
      const latest = await api("/tasks/" + item.id);
      if (
        sameScope(item.scope, latest) &&
        String(latest.revision) !== item.revision
      ) {
        edit({ ...m, current: read(latest, zone) });
      }
    } catch (e) {
      fail((e as Error).message);
      edit(m);
    }
  }
  function drop(e: DragEvent, day: string) {
    e.preventDefault();
    const m = drag.current;
    stop();
    if (
      !m ||
      m.from === day ||
      e.dataTransfer.getData(mime) !== taskKey(m.item)
    )
      return;
    void move({ ...m, to: day });
  }
  async function quick(day: string, schedule: boolean) {
    if (disabled || !draft.trim()) return;
    if (schedule) {
      const start = offsets(day + "T09:00", zone)[0] || day;
      create({
        ...newTask(draft.trim(), start),
        endAt: day,
        due: day,
        taskType: "schedule",
      });
    } else if (
      await perform({
        type: "task.create",
        task: newTask(draft.trim(), day),
        scope: data!.taskScope,
      })
    ) {
      add("");
      type("");
    }
  }
  function card(item: Entry, day: string) {
    const goal = day === "goals",
      due = dayOf(endOf(item));
    return (
      <article
        className={
          "plan-card" + (item.position === "deadline" ? " deadline" : "")
        }
        key={taskKey(item)}
        data-task-id={item.id}
        draggable={!disabled && !goal}
        onDragStart={(e) => {
          drag.current = target(item, day);
          hold(snapshot);
          e.dataTransfer.effectAllowed = "move";
          e.dataTransfer.setData(mime, taskKey(item));
        }}
        onDragEnd={cancel}
      >
        <button className="text-button task-title" onClick={() => open(item)}>
          {item.title}
        </button>
        <TaskTime task={item} base={snapshot!.today} />
        {goal && <small>{displayPlanLabel(item.period, item.date)}</small>}
        {item.ongoing && <small>进行中 · 按截止定位</small>}
        {item.position === "deadline" && (
          <small>○ 独立截止 · 拖动仅改安排</small>
        )}
        {item.conflict && (
          <small className="action-warning">日期或时刻冲突</small>
        )}
        {dayOf(item.startAt) < day && item.startAt && due >= day && !goal && (
          <small>从 {dayOf(item.startAt)} 延续</small>
        )}
        <div className="plan-tools">
          {!goal && (
            <button
              className="text-button"
              disabled={disabled}
              onClick={() => edit(target(item, day))}
            >
              改期
            </button>
          )}
          {due && (item.period === "day" || item.position === "deadline") && (
            <button
              className="text-button"
              disabled={disabled}
              onClick={() =>
                edit({ item, from: due, to: due, intent: "deadline" })
              }
            >
              仅改截止
            </button>
          )}
          <button
            className="text-button"
            disabled={disabled}
            onClick={() =>
              void perform({
                type: "task.complete",
                task: item,
                completed: true,
              })
            }
          >
            完成
          </button>
          {!goal && (
            <button
              className="text-button"
              disabled={disabled || due === now}
              onClick={() =>
                void perform({
                  type: "task.patch",
                  task: item,
                  fields: {
                    endAt: now,
                    ...(dayOf(item.startAt) > now ? { startAt: "" } : {}),
                  },
                })
              }
            >
              今天
            </button>
          )}
        </div>
      </article>
    );
  }
  function more(day: string, cell: Cell) {
    return (
      cell.next_cursor && (
        <button
          className="text-button"
          disabled={disabled}
          onClick={() => void fetchDay(day, cell.next_cursor)}
        >
          另 {cell.total - cell.items.length} 项
        </button>
      )
    );
  }
  function cell(day: string, c: Cell) {
    const weekday = new Date(day + "T12:00:00Z").getUTCDay(),
      weekend = weekday === 0 || weekday === 6;
    return (
      <section
        key={day}
        id={"day-" + day}
        className={[
          "plan-day",
          week ? "week-day" : "",
          weekend ? "weekend" : "",
          day === snapshot!.today ? "is-today" : "",
          over === day ? "drop-ready" : "",
        ].join(" ")}
        aria-label={day}
        onDragOver={(e) => {
          if (drag.current) {
            e.preventDefault();
            e.dataTransfer.dropEffect = "move";
            highlight(day);
          }
        }}
        onDragLeave={(e) => {
          if (!e.currentTarget.contains(e.relatedTarget as Node)) highlight("");
        }}
        onDrop={(e) => drop(e, day)}
      >
        <header>
          <button
            className="text-button"
            aria-label={day + " 添加"}
            onClick={() => add(day)}
          >
            <strong>{day.slice(5).replace("-", "/")}</strong> 周
            {"日一二三四五六"[weekday]}
            {weekend ? " · 周末" : ""}
            {day === snapshot!.today ? " · 今天" : ""} ＋
          </button>
          <small>{c.total} 项</small>
        </header>
        {adding === day && (
          <form
            className="plan-add"
            onSubmit={(e) => {
              e.preventDefault();
              void quick(day, view === "schedule");
            }}
          >
            <input
              className="form-input"
              autoFocus
              required
              maxLength={512}
              placeholder="事项标题"
              aria-label={day + " 的新事项"}
              value={draft}
              onChange={(e) => type(e.target.value)}
            />
            {view !== "schedule" && (
              <button className="primary" disabled={!draft.trim() || disabled}>
                创建待办
              </button>
            )}
            <button
              className="secondary"
              type="button"
              disabled={!draft.trim() || disabled}
              onClick={() => void quick(day, true)}
            >
              创建日程
            </button>
            <button
              className="text-button"
              type="button"
              onClick={() => add("")}
            >
              取消
            </button>
          </form>
        )}
        <div className={view === "future" ? "plan-columns" : "plan-stack"}>
          {view === "future"
            ? ["schedule", "todo"].map((kind) => (
                <div key={kind}>
                  <small>{kind === "schedule" ? "日程" : "待办"}</small>
                  {c.items
                    .filter((i) => i.taskType === kind)
                    .map((i) => card(i, day))}
                </div>
              ))
            : c.items.map((i) => card(i, day))}
        </div>
        {more(day, c)}
      </section>
    );
  }
  const goals = snapshot?.days.goals;
  return (
    <div className="plan-view">
      <nav className="action-toolbar plan-nav" aria-label="规划日期">
        {([previous, next] as string[]).map((d, i) => (
          <button
            key={i}
            className="secondary"
            disabled={!i && firstMonth}
            onClick={() => navigate(d)}
            onDragOver={(e) => flip(e, d)}
            onDragLeave={() => {
              clearTimeout(edge.current);
              edge.current = undefined;
            }}
          >
            {i ? "下一" : "上一"}
            {week ? "周" : "月"}
          </button>
        ))}
        <strong>{displayPlanLabel(unit, anchor)}</strong>
        <input
          aria-label="查看计划日期"
          className="secondary"
          type="date"
          value={anchor}
          min={view === "future" ? now : undefined}
          onChange={(e) => e.target.value && go(e.target.value)}
        />
        <button className="text-button" onClick={() => go(now)}>
          回到今天
        </button>
        <select
          aria-label="每日展开数量"
          className="secondary"
          value={limit}
          onChange={(e) => size(+e.target.value)}
        >
          {Array.from({ length: 9 }, (_, i) => 10 + 5 * i).map((n) => (
            <option key={n} value={n}>
              每日 {n} 项
            </option>
          ))}
        </select>
      </nav>
      {error && (
        <p role="alert">
          {error}{" "}
          <button className="text-button" onClick={refresh}>
            重试
          </button>
        </p>
      )}
      {loading && <small role="status">正在更新…</small>}
      {snapshot && !accessDenied && (
        <>
          <div className="action-toolbar">
            <strong>
              {week ? "本周" : "当月"} {snapshot.total} 项 · 冲突{" "}
              {snapshot.conflicts} 项
            </strong>
            <Link to="/planner?view=reschedule">
              待重排 {snapshot.reschedule} 项
            </Link>
            <small>{snapshot.timezone} · 本次不提醒</small>
          </div>
          <p className="inline-note">
            点日期添加，拖至上方翻页按钮可跨{week ? "周" : "月"}
            移动。也可点“改期”选择新日期。
          </p>
          {changed && (
            <button className="text-button" onClick={() => go(changed)}>
              前往新日期 {changed}
            </button>
          )}
          {editing && (
            <div className="plan-move" role="group" aria-label="改期">
              <strong>
                {editing.item.title} ·{" "}
                {editing.intent === "arrange"
                  ? "仅改安排日，保留截止"
                  : editing.intent === "deadline"
                    ? "仅改截止"
                    : "平移排期，保留当地钟点"}
              </strong>
              <small>原排期 {describe(editing.item)}</small>
              {editing.current && (
                <p role="alert">
                  服务器已更新 {describe(editing.current)}
                  。请核对日期，再确认重新应用。
                </p>
              )}
              <div className="plan-tools">
                <input
                  type="date"
                  className="secondary"
                  aria-label="改到日期"
                  value={editing.to}
                  onChange={(e) => edit({ ...editing, to: e.target.value })}
                />
                <button
                  className="primary"
                  disabled={
                    disabled || !editing.to || editing.to === editing.from
                  }
                  onClick={() => void move(editing)}
                >
                  {editing.current ? "重新应用" : "确认改期"}
                </button>
                <button className="text-button" onClick={() => edit(undefined)}>
                  取消
                </button>
              </div>
            </div>
          )}
          {Array.from(new Set(held ? [held, snapshot] : [snapshot])).map(
            (s) => (
              <div
                key={s.start}
                className={
                  (s !== snapshot ? "plan-held " : "") +
                  (week ? "week-scroll" : "")
                }
              >
                <div className={week ? "week-grid" : "plan-list"}>
                  {Object.entries(s.days)
                    .filter(([key]) => key !== "goals")
                    .map(([day, c]) => cell(day, c))}
                </div>
              </div>
            ),
          )}
          {!!goals?.total && (
            <section className="plan-goals">
              <h3>周期目标 · {goals.total}</h3>
              {goals.items.map((i) => card(i, "goals"))}
              {more("goals", goals)}
            </section>
          )}
        </>
      )}
      {notice}
      {creating && (
        <CreateTask
          initial={creating}
          close={(saved) => {
            create(undefined);
            if (saved) {
              type("");
              add("");
            }
          }}
        />
      )}
    </div>
  );
}

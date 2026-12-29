import { ask, discard } from "../lib/confirm";
import {
  useEffect,
  useRef,
  useState,
  type DragEvent,
  type ReactNode,
} from "react";
import { Link } from "react-router-dom";
import { useLibrary } from "../data/context";
import { api, capabilities } from "../data/session";
import { readTask, taskKey } from "../data/tasks";
import { sameScope } from "../data/operations";
import type { Task } from "../data/types";
import {
  dayOf,
  endOf,
  labelTime,
  normalizeTask,
  offsets,
} from "../lib/task-time";
import {
  displayPlanLabel,
  normalizePlanDate,
  shiftPlanDate,
} from "../lib/domain";
import { moveFields } from "../lib/plan-move";
import { Icon } from "./Primitives";
import { TaskTime, useTaskAction } from "./Actions";
import { CreateTask, newTask } from "./Timing";

type Entry = Task & { position: string; ongoing: boolean; conflict: boolean };
type Cell = {
  items: Entry[];
  total: number;
  done: number;
  next_cursor?: string;
};
type Snapshot = {
  period: string;
  days: Record<string, Cell>;
  visible: number;
  done: number;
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
  toolbar,
  view,
  date,
  now,
  query,
  showDone,
  goal,
  open,
  navigate,
}: {
  toolbar: ReactNode;
  view: "week" | "schedule" | "future" | "month" | "year";
  showDone: boolean;
  goal: () => void;
  date: string;
  now: string;
  query: string;
  open: (t: Task) => void;
  navigate: (d: string) => void;
}) {
  const { data, accessDenied } = useLibrary();
  const { perform, busy, notice } = useTaskAction(showDone);
  const [snapshot, show] = useState<Snapshot>(),
    [error, fail] = useState(""),
    [loading, wait] = useState(false);
  const [version, reload] = useState(0);
  const [adding, add] = useState(""),
    [draft, type] = useState(""),
    [creating, create] = useState<Task>();
  const [editing, edit] = useState<Move>(),
    [changed, locate] = useState("");
  const [over, highlight] = useState(""),
    [held, hold] = useState<Snapshot>();
  const reveal = useRef<HTMLElement | null>(null);
  const entry = useRef<HTMLFormElement>(null);
  useEffect(() => {
    if (adding) entry.current?.scrollIntoView({ block: "nearest" });
  }, [adding]);
  const drag = useRef<Move | undefined>(undefined),
    edge = useRef<number | undefined>(undefined),
    request = useRef(0);
  const week = view === "week";
  const year = view === "year";
  const unit = year ? "year" : week ? "week" : "month";
  const anchor = view === "future" && date < now ? now : date;
  const periodStart = normalizePlanDate(unit, anchor);
  const period = view + ":" + periodStart;
  // 换周、月、年时不要让新日期标题下的旧日历接收点击。跨期拖放保留源格。
  const currentPeriod = snapshot?.period === period || !!held;
  const selected = year ? normalizePlanDate("month", anchor) : anchor;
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
      include_done: String(showDone),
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
        const count = snapshot?.days[d]?.items.length || 0;
        while (!day && days[d].next_cursor && days[d].items.length < count) {
          p.set("day", d);
          p.set("cursor", days[d].next_cursor!);
          const more = await api("/actions/plan?" + p);
          if (id !== request.current || !sameScope(data!.taskScope, more))
            return;
          days[d].items.push(
            ...more.days[d].items.map((r: any) => read(r, result.timezone)),
          );
          days[d].next_cursor = more.days[d].next_cursor;
        }
      }
      show({ ...result, days, period });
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
  }, [
    periodStart,
    view,
    now,
    query,
    showDone,
    data?.tasks,
    zone,
    version,
    accessDenied,
  ]);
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
  async function go(day: string, grid?: HTMLElement) {
    if (!day) return;
    if (
      adding &&
      draft &&
      !(await discard("放弃尚未添加的事项，切换日期？", "放弃输入"))
    )
      return;
    add("");
    type("");
    edit(undefined);
    locate("");
    reveal.current = grid ?? null;
    navigate(day);
  }
  function revealDetail(grid: HTMLElement) {
    const panel = grid.nextElementSibling;
    if (panel && panel.getBoundingClientRect().top > window.innerHeight - 240) {
      grid.scrollIntoView({
        block: "start",
        behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches
          ? "instant"
          : "smooth",
      });
    }
  }
  useEffect(() => {
    const grid = reveal.current;
    reveal.current = null;
    if (!grid) return;
    // 外壳在路由切换的首帧还原滚动位置，之后再确保日期和明细一起可见。
    const frame = requestAnimationFrame(() => revealDetail(grid));
    return () => cancelAnimationFrame(frame);
  }, [selected]);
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
        !(await ask({
          title: "重新应用排期",
          message: "保留最新版本的其他内容，重新应用以下排期？",
          detail: [describe({ ...item, ...values })],
          confirm: "应用排期",
        }))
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
    if (disabled) return;
    if (schedule) {
      const start = offsets(day + "T09:00", zone)[0] || day;
      create({
        ...newTask(draft.trim(), start),
        endAt: day,
        due: day,
        taskType: "schedule",
      });
    } else if (
      draft.trim() &&
      (await perform({
        type: "task.create",
        task: newTask(draft.trim(), day),
        scope: data!.taskScope,
      }))
    ) {
      add("");
      type("");
    }
  }
  function card(item: Entry, day: string) {
    const movable = !item.done && !year && day !== "goals";
    return (
      <article
        className={"planner-item" + (item.done ? " done" : "")}
        key={item.id}
        data-task-id={item.id}
        draggable={movable && !disabled}
        onDragStart={(e) => {
          if (!movable || disabled) return;
          drag.current = target(item, day);
          hold(snapshot);
          e.dataTransfer.effectAllowed = "move";
          e.dataTransfer.setData(mime, taskKey(item));
        }}
        onDragEnd={cancel}
      >
        <button
          className="check"
          disabled={disabled}
          aria-pressed={item.done}
          aria-label={(item.done ? "撤销完成" : "完成") + item.title}
          onClick={() =>
            void perform({
              type: "task.complete",
              task: item,
              completed: !item.done,
            })
          }
        >
          {item.done && <Icon name="check" />}
        </button>
        <div className="action-title">
          <button className="text-button task-title" onClick={() => open(item)}>
            {item.title}
          </button>
          <TaskTime task={item} base={snapshot!.today} />
          {item.conflict && (
            <small className="action-warning">日期或时刻冲突</small>
          )}
          {item.ongoing && !item.done && view === "future" && (
            <small>按截止定位</small>
          )}
        </div>
        {movable && (
          <button
            className="text-button task-date-menu"
            disabled={disabled}
            aria-label={"改期 · " + item.title}
            onClick={() => edit(target(item, day))}
          >
            <Icon name="calendar" />
            改期
          </button>
        )}
      </article>
    );
  }
  function contents(day: string, cell: Cell) {
    return (
      <>
        {cell.items.map((item) => card(item, day))}
        {cell.next_cursor && (
          <button
            className="text-button"
            disabled={disabled}
            onClick={() => void fetchDay(day, cell.next_cursor)}
          >
            另 {cell.total - cell.items.length} 项
          </button>
        )}
      </>
    );
  }
  function detail(day: string, cell: Cell) {
    return (
      <section className="plan-detail" aria-label={day + " 事项"}>
        <header>
          <strong>
            {year
              ? displayPlanLabel("month", day)
              : displayPlanLabel("day", day).replace(
                  now.slice(0, 4) + "年",
                  "",
                )}
            {day === now && !year ? " · 今天" : ""}
          </strong>
          <small>{cell.total} 项</small>
          {!year &&
            (capabilities()?.period_enabled ||
              (capabilities()?.capture_enabled && day <= now)) && (
              <Link
                className="day-record-link"
                aria-label={day + " 查看当日记录"}
                title="查看当日记录"
                to={"/captures?day=" + day}
              >
                <Icon name="journal" />
              </Link>
            )}
          {year ? (
            <Link to={"/planner?view=month&date=" + day}>查看月历</Link>
          ) : adding === day ? (
            <button
              className="text-button"
              disabled={disabled}
              onClick={() => {
                type("");
                add("");
              }}
            >
              取消
            </button>
          ) : (
            <button
              className="text-button plan-create"
              disabled={disabled}
              aria-label={day + " 添加"}
              onClick={() => add(day)}
            >
              <Icon name="plus" />
              添加事项
            </button>
          )}
        </header>
        {adding === day && (
          <form
            className="plan-add"
            ref={entry}
            onSubmit={(e) => {
              e.preventDefault();
              void quick(day, view === "schedule");
            }}
          >
            <input
              autoFocus
              required
              className="form-input"
              maxLength={512}
              placeholder="事项标题"
              aria-label={day + " 的新事项"}
              value={draft}
              onChange={(e) => type(e.target.value)}
              onKeyDown={(e) => {
                if (
                  e.key === "Enter" &&
                  (e.nativeEvent.isComposing || e.keyCode === 229)
                )
                  e.preventDefault();
                if (e.key === "Escape" && !e.nativeEvent.isComposing) add("");
              }}
            />
            {view !== "schedule" && (
              <button className="primary" disabled={!draft.trim() || disabled}>
                添加
              </button>
            )}
            <button
              className={view === "schedule" ? "primary" : "secondary"}
              type="button"
              disabled={disabled}
              onClick={() => void quick(day, true)}
            >
              新建日程
            </button>
            {view !== "schedule" && (
              <button
                type="button"
                className="icon-btn quick-options"
                title="设置排期、提醒与说明"
                aria-label="详细设置"
                onClick={() => create(newTask(draft.trim(), day))}
                disabled={disabled}
              >
                <Icon name="sliders" />
              </button>
            )}
          </form>
        )}
        {!cell.total && !adding && (
          <p>
            {query.trim()
              ? "没有匹配的事项。"
              : year
                ? "本月还没有安排。"
                : "当天没有安排。"}
          </p>
        )}
        {contents(day, cell)}
      </section>
    );
  }
  function calendar(s: Snapshot) {
    const goals = s.days.goals;
    const detailDay = s.days[selected]
      ? selected
      : drag.current?.from || selected;
    const cell = s.days[detailDay];
    const start = normalizePlanDate(unit, s.start);
    const first = (new Date(start + "T12:00:00Z").getUTCDay() + 6) % 7;
    const dates = Object.keys(s.days)
      .filter((day) => day !== "goals")
      .sort();
    if (!year && !week && s.start > start) {
      for (let d = s.start; d > start; ) {
        d = shiftPlanDate("day", d, -1);
        dates.unshift(d);
      }
    }
    return (
      <div
        key={s.start}
        className={"plan-layout " + unit + (s !== snapshot ? " plan-held" : "")}
      >
        <div
          className="period-grid"
          role="group"
          aria-label={year ? "年度概览" : week ? "本周安排" : "月历"}
        >
          {!year &&
            ["一", "二", "三", "四", "五", "六", "日"].map((day) => (
              <span key={day}>周{day}</span>
            ))}
          {dates.map((day, index) => {
            const c = s.days[day],
              total = c?.total || 0,
              done = c?.done || 0;
            const current = year
              ? now.slice(0, 7) === day.slice(0, 7)
              : day === now;
            const title = displayPlanLabel(year ? "month" : "day", day);
            return (
              <button
                type="button"
                key={day}
                style={
                  !year && !index ? { gridColumnStart: first + 1 } : undefined
                }
                aria-label={title + "，共" + total + "项，已完成" + done + "项"}
                aria-pressed={day === selected}
                aria-current={current ? "date" : undefined}
                disabled={!c}
                className={
                  (over === day ? "drop-ready " : "") +
                  (done && total === done ? "finished" : "")
                }
                onClick={(e) => {
                  const grid = e.currentTarget.parentElement!;
                  if (day === selected) revealDetail(grid);
                  else void go(day, grid);
                }}
                onDrop={(e) => {
                  if (!year) drop(e, day);
                }}
                onDragLeave={() => highlight("")}
                onDragOver={(e) => {
                  if (!drag.current || year || !c) return;
                  e.preventDefault();
                  e.dataTransfer.dropEffect = "move";
                  highlight(day);
                }}
              >
                <strong>
                  {year
                    ? Number(day.slice(5, 7)) + " 月"
                    : Number(day.slice(8))}
                </strong>
                {year ? (
                  total > 0 && (
                    <>
                      <small>
                        {done === total ? (
                          <>
                            <Icon name="check" />
                            已完成
                          </>
                        ) : (
                          total - done + " 项待办"
                        )}
                      </small>
                      <progress
                        max={total}
                        value={done}
                        title={`已完成 ${done} / ${total}`}
                        aria-label={title + " 完成进度"}
                      />
                    </>
                  )
                ) : (
                  <small>
                    {total > 0 ? (
                      done === total ? (
                        <Icon name="check" />
                      ) : (
                        <>
                          {total - done}
                          <span> 项待办</span>
                        </>
                      )
                    ) : null}
                  </small>
                )}
              </button>
            );
          })}
        </div>
        {cell && detail(detailDay, cell)}
        {goals && view !== "future" && (!year || !!goals.total) && (
          <section className="plan-goals">
            <header>
              <strong>{year ? "年度" : week ? "本周" : "本月"}目标</strong>
              <small>{goals.total} 项</small>
              {!year && (
                <button className="text-button" onClick={goal}>
                  <Icon name="plus" />
                  添加目标
                </button>
              )}
            </header>
            {contents("goals", goals)}
          </section>
        )}
        {view === "future" && !!goals?.total && (
          <section className="plan-goals">
            <header>
              <strong>周期目标</strong>
              <small>{goals.total} 项</small>
            </header>
            {contents("goals", goals)}
          </section>
        )}
      </div>
    );
  }
  const weekEnd = shiftPlanDate("day", periodStart, 6);
  const rangeLabel = week
    ? periodStart.replaceAll("-", "/") +
      " – " +
      weekEnd
        .slice(periodStart.slice(0, 4) === weekEnd.slice(0, 4) ? 5 : 0)
        .replaceAll("-", "/")
    : displayPlanLabel(unit, anchor);
  const periodName = week ? "周" : year ? "年" : "月";
  return (
    <div className="plan-view" aria-busy={loading}>
      <div className="plan-controls">
        <nav className="plan-nav" aria-label="规划日期">
          {[previous, next].map((d, i) => (
            <button
              key={i}
              className="icon-btn plan-nav-button"
              aria-label={(i ? "下一" : "上一") + periodName}
              disabled={(!i && firstMonth) || !d}
              onClick={() => go(d)}
              onDragOver={(e) => flip(e, d)}
              onDragLeave={() => {
                clearTimeout(edge.current);
                edge.current = undefined;
              }}
            >
              <Icon name={i ? "chevron-right" : "chevron-left"} />
            </button>
          ))}
          <label className="plan-jump">
            <strong>{rangeLabel}</strong>
            <Icon name="calendar" />
            <input
              type="date"
              value={anchor}
              min={view === "future" ? now : undefined}
              aria-label="查看计划日期"
              onClick={(e) => e.currentTarget.showPicker?.()}
              onChange={(e) => go(e.target.value)}
            />
          </label>
          {selected !== (year ? normalizePlanDate("month", now) : now) && (
            <button className="text-button" onClick={() => go(now)}>
              {year ? "回到本月" : "回到今天"}
            </button>
          )}
        </nav>
        {toolbar}
      </div>
      {error && (
        <p role="alert">
          {error}{" "}
          <button className="text-button" onClick={refresh}>
            重试
          </button>
        </p>
      )}
      {loading && !currentPeriod && <small role="status">正在更新…</small>}
      {snapshot && currentPeriod && !accessDenied && (
        <>
          <div className="plan-stats">
            <span>
              {snapshot.visible - snapshot.done} 项待完成
              {showDone && " · " + snapshot.done + " 项已完成"}
            </span>
            {snapshot.conflicts > 0 && (
              <span className="action-warning">
                冲突 {snapshot.conflicts} 项
              </span>
            )}
            {snapshot.reschedule > 0 && (
              <Link to="/planner?view=reschedule">
                待重排 {snapshot.reschedule} 项
              </Link>
            )}
          </div>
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
                {editing.item.period === "day" && !!endOf(editing.item) && (
                  <button
                    className="text-button"
                    onClick={() => {
                      const deadline = editing.intent !== "deadline";
                      const from = deadline
                        ? dayOf(endOf(editing.item))
                        : editing.item.date;
                      edit({
                        ...editing,
                        from,
                        to: from,
                        intent: deadline ? "deadline" : "arrange",
                      });
                    }}
                  >
                    {editing.intent === "deadline" ? "仅改安排" : "仅改截止"}
                  </button>
                )}

                <input
                  type="date"
                  className="secondary"
                  autoFocus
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
          {held && held.start !== snapshot.start && calendar(held)}
          {calendar(snapshot)}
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

import { taskPlan } from "../components/task-plan";
import { ReminderPanel } from "../components/Reminders";
import { Actions, TaskTime, useTaskAction } from "../components/Actions";
import { CreateTask, newTask } from "../components/Timing";
import { InactiveTasks } from "../components/InactiveTasks";
import { InlineTodos } from "../captures";
import { capabilities } from "../data/session";
import { normalizeTask } from "../lib/task-time";
import { FirstSource, MoreTasks } from "../components/TaskSources";
import { readTask, taskKey, sameScope, type TaskCommand } from "../data/tasks";
import { api } from "../data/session";
import { useEffect, useRef, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { useLibrary } from "../data/context";
import { type Task, today, uid } from "../data/types";
import {
  taskInView,
  normalizePlanDate,
  taskOverdue,
  displayPlanLabel,
  shiftPlanDate,
} from "../lib/domain";
import { Icon, ErrorMessage, Empty } from "../components/Primitives";
import { TaskDialog } from "../components/TaskDialog";
import { useTaskWindow } from "../components/TaskWindow";
import { Planning } from "../components/Planning";
import { WeekPlanner } from "../components/WeekPlanner";
const shortcuts = ["today", "week", "month", "year", "all"];
const goalLabels: Record<string, string> = {
  week: "周目标",
  month: "月目标",
  year: "年目标",
};
export function Planner() {
  const { data, run, notify, mode } = useLibrary();
  const quickInput = useRef<HTMLInputElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const tabs = useRef<HTMLDivElement>(null);
  const searchInput = useRef<HTMLInputElement>(null);
  const doneToggle = useRef<HTMLInputElement>(null);
  const returnTo = useRef<{
    task: Task;
    control: "check" | "task-title";
  } | null>(null);
  const mutation = useRef(false);
  const dragged = useRef<Task | null>(null);
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const views: Record<string, string> = {
    today: "今天",
    day: "指定日",
    week: "本周",
    month: "本月",
    year: "本年",
    long: "未安排",
    overdue: "逾期",
    all: "全部",
    missed: "错过安排",
    reschedule: "待重排目标",
    cancelled: "已取消",
    ...(capabilities()?.inline_todos_enabled ? { inline: "文内待办" } : {}),
  };
  const calendar = params.get("layout") !== "list";
  // 旧启动项 /planner?view=day 指向今天。指定日总是携带明确日期。
  const requestedView =
    params.get("view") === "day" && !params.has("date")
      ? "today"
      : params.get("view") || "today";
  const oldMonth = requestedView === "future" || requestedView === "schedule";
  const view = oldMonth
    ? "month"
    : Object.hasOwn(views, requestedView)
      ? requestedView
      : "today";
  const kind = oldMonth ? requestedView : params.get("kind");
  const monthFilter = kind === "future" || kind === "schedule" ? kind : "month";
  const dialogAction = useTaskAction();
  const [creating, create] = useState<Task>();
  const [priority, filterPriority] = useState("");
  const zone = data!.preferences.timezone || "Asia/Shanghai";
  const planned =
    mode === "api" && calendar && ["week", "month", "year"].includes(view);
  const custom =
    planned ||
    (view === "overdue" && mode === "api") ||
    ["today", "missed", "reschedule", "cancelled", "inline"].includes(view);
  const [clock, setClock] = useState(() => new Date());
  useEffect(() => {
    const timer = setInterval(() => setClock(new Date()), 60000);
    return () => clearInterval(timer);
  }, []);
  const now = today(data!.preferences.timezone, clock);
  const requestedDate = params.get("date") || now;
  const date =
    /^\d{4}-\d{2}-\d{2}$/.test(requestedDate) &&
    normalizePlanDate("day", requestedDate) === requestedDate
      ? requestedDate
      : now;
  const quick = !custom || view === "today";
  const [searching, setSearching] = useState(false);
  const [query, setQuery] = useState(""),
    [editing, setEditing] = useState<Task | null>(null),
    [showDone, setShowDone] = useState(true),
    [busy, setBusy] = useState("");
  // 写回会按新修订重建整行，弹窗保存的旧按钮可能已不在文档中。
  useEffect(() => {
    if (busy || editing || !returnTo.current) return;
    const { task, control } = returnTo.current;
    returnTo.current = null;
    if (
      document.activeElement !== document.body ||
      !sameScope(task.scope, data!.taskScope)
    )
      return;
    const button = list.current?.querySelector<HTMLButtonElement>(
      `[data-task-id="${CSS.escape(task.id)}"] .${control}`,
    );
    if (button?.getClientRects().length) button.focus();
    else doneToggle.current?.focus();
  }, [busy, editing, data!.taskScope]);
  const taskId = params.get("task");
  useEffect(() => {
    if (!taskId || editing?.id === taskId) return;
    const task = data!.tasks.find((t) => t.id === taskId);
    if (task) {
      setEditing(task);
      return;
    }
    if (mode === "demo") return;
    let live = true;
    void api("/tasks/" + encodeURIComponent(taskId))
      .then((row) => {
        if (!live || !sameScope(row, data!.taskScope)) return;
        if (row.promoted_project_id) {
          if (capabilities()?.projects_enabled) {
            navigate("/projects/" + row.promoted_project_id, { replace: true });
          } else {
            setError("该任务已升级为项目，请先在设置中启用项目。");
          }
          return;
        }
        setEditing(readTask(row));
      })
      .catch((e) => {
        if (live) setError(e.message);
      });
    return () => {
      live = false;
    };
  }, [taskId, data, editing, mode, navigate]);
  const scope = useRef(data!.taskScope);
  const [title, setTitle] = useState(""),
    [quickDate, setQuickDate] = useState<string | null>(null),
    [showQuickDate, setShowQuickDate] = useState(false),
    [error, setError] = useState("");
  const changeView = (next: string) => {
    if (next === "inline") {
      setSearching(false);
      setQuery("");
    }
    setParams({
      view: next,
      date: now,
    });
    setQuickDate(null);
    setShowQuickDate(false);
  };
  const timeView = ["day", "week", "month", "year"].includes(view);
  const period = (timeView ? view : "none") as Task["period"];
  const dateLabel = timeView ? displayPlanLabel(view, date) : views[view];
  const tomorrow = shiftPlanDate("day", now, 1);
  const defaultDay = view === "today" ? now : view === "day" ? date : "";
  const quickLabel =
    defaultDay === now
      ? "今天"
      : defaultDay === tomorrow
        ? "明天"
        : defaultDay
          ? defaultDay.slice(5).replace("-", "/")
          : goalLabels[view] || "未安排";
  const { date: plannedDate, period: plannedPeriod } = taskPlan(
    view,
    date,
    now,
    quickDate,
  );
  const openCreate = () => {
    const initial = newTask(title);
    if (plannedPeriod === "day") initial.startAt = plannedDate;
    else Object.assign(initial, { period: plannedPeriod, date: plannedDate });
    create(initial);
  };
  useEffect(() => {
    const tab = tabs.current?.querySelector<HTMLElement>(
      '[aria-pressed="true"]',
    );
    tab?.scrollIntoView({ block: "nearest", inline: "nearest" });
  }, [view]);
  useEffect(() => {
    const focus = (e: KeyboardEvent) => {
      if (
        e.defaultPrevented ||
        e.ctrlKey ||
        e.altKey ||
        e.metaKey ||
        e.shiftKey ||
        e.isComposing ||
        document.querySelector("dialog[open]") ||
        (e.target instanceof Element &&
          e.target.closest("input,textarea,select,[contenteditable]"))
      )
        return;
      const target =
        e.key === "/"
          ? searchInput.current
          : e.key === "n"
            ? quickInput.current ||
              list.current?.querySelector<HTMLInputElement>(
                ".plan-add input",
              ) ||
              list.current?.querySelector<HTMLButtonElement>(
                "button.plan-create",
              ) ||
              list.current
                ?.closest(".planner-page")
                ?.querySelector<HTMLButtonElement>(".page-head .primary")
            : null;
      if (target) {
        e.preventDefault();
        if (target === searchInput.current) setSearching(true);
        if (target instanceof HTMLButtonElement) target.click();
        else target.focus();
      }
    };
    window.addEventListener("keydown", focus);
    return () => window.removeEventListener("keydown", focus);
  }, []);
  useEffect(() => {
    if (searching) searchInput.current?.focus();
  }, [searching]);
  const listed = useTaskWindow(
    view,
    date,
    query,
    priority,
    !custom && view !== "overdue",
    showDone,
  );
  const hasMore = listed.active ? !!listed.result?.next : !!data!.taskCursor;
  const rows = (custom ? [] : (listed.result?.items ?? data!.tasks))
    .map((t) => normalizeTask(t, zone))
    .filter((t) => !priority || t.priority === priority)
    .filter(
      (t) =>
        listed.result ||
        (taskInView(t, view, view === "overdue" ? now : date, now) &&
          `${t.title} ${t.description}`
            .toLocaleLowerCase()
            .includes(query.trim().toLocaleLowerCase())),
    )
    .sort(
      (a, b) =>
        (a.due || a.date || "9999").localeCompare(b.due || b.date || "9999") ||
        a.title.localeCompare(b.title),
    );
  const todo = rows.filter((t) => !t.done),
    done = rows.filter((t) => t.done);
  const save = async (command: TaskCommand) => {
    if (mutation.current) return;
    mutation.current = true;
    setBusy(command.task.id);
    setError("");
    try {
      await run(command);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      mutation.current = false;
      setBusy("");
    }
  };
  const addDay = async (day: string, title: string) => {
    if (!title.trim() || mutation.current) return false;
    mutation.current = true;
    setBusy("new-day");
    setError("");
    try {
      await run({
        type: "task.create",
        scope: scope.current,
        task: {
          id: uid(),
          title: title.trim(),
          description: "",
          period: "day",
          date: day,
          due: "",
          noteId: "",
          done: false,
        },
      });
      notify(`已添加到 ${day}`);
      return true;
    } catch (e) {
      setError((e as Error).message);
      return false;
    } finally {
      mutation.current = false;
      setBusy("");
    }
  };
  const add = async () => {
    if (!title.trim() || mutation.current) return;
    mutation.current = true;
    const task: Task = {
      id: uid(),
      title: title.trim(),
      description: "",
      period: plannedPeriod,
      date: normalizePlanDate(plannedPeriod, plannedDate),
      due: "",
      noteId: "",
      done: false,
    };
    setBusy(task.id);
    setError("");
    try {
      await run({ type: "task.create", scope: scope.current, task });
      notify(
        `已添加“${task.title}” · ${displayPlanLabel(task.period, task.date)}`,
      );
      setTitle("");
      setQuickDate(null);
      setShowQuickDate(false);
      if (
        document.activeElement === document.body ||
        quickInput.current?.form?.contains(document.activeElement)
      )
        quickInput.current?.focus();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      mutation.current = false;
      setBusy("");
    }
  };
  const row = (t: Task) => (
    <div
      className={`planner-item ${t.done ? "done" : ""}`}
      key={t.id}
      data-task-id={t.id}
      draggable={view === "week" && calendar && !busy}
      onDragStart={(e) => {
        dragged.current = t;
        e.dataTransfer.setData("application/x-gulunote-task", taskKey(t));
        e.dataTransfer.effectAllowed = "move";
      }}
    >
      <button
        className="check"
        aria-label={`${t.done ? "撤销完成" : "完成"}${t.title}`}
        aria-pressed={t.done}
        disabled={!!busy}
        onClick={() => {
          returnTo.current = { task: t, control: "check" };
          void save({ type: "task.complete", task: t, completed: !t.done });
        }}
      >
        {t.done && <Icon name="check" />}
      </button>
      <div className="task-main">
        <button
          className="text-button task-title"
          onClick={() => {
            returnTo.current = { task: t, control: "task-title" };
            setEditing(t);
          }}
        >
          {t.title}
        </button>
        <TaskTime task={t} base={now} />
        {taskOverdue(t, now) && (
          <small className="action-warning">已逾期</small>
        )}
        <FirstSource task={t} />
      </div>
    </div>
  );
  const grouped = new Map<string, Task[]>();
  for (const t of showDone ? rows : todo) {
    const key = taskOverdue({ ...t, done: false }, now)
      ? "逾期"
      : t.period === "none"
        ? t.startAt || t.endAt
          ? "已排期"
          : "未安排"
        : displayPlanLabel(t.period, t.date);
    grouped.set(key, [...(grouped.get(key) || []), t]);
  }
  const toolbar = (
    <div className="planner-toolbar">
      {!custom && (
        <select
          className="secondary"
          aria-label="筛选优先级"
          value={priority}
          onChange={(e) => filterPriority(e.target.value)}
        >
          <option value="">全部优先级</option>
          <option value="high">高</option>
          <option value="normal">普通</option>
          <option value="low">低</option>
        </select>
      )}
      {timeView && view !== "day" && (view === "week" || mode === "api") && (
        <div className="view-switch" aria-label="计划显示方式">
          <button
            className={calendar ? "chosen" : ""}
            aria-pressed={calendar}
            onClick={() => setParams({ view, date })}
          >
            {view === "week" ? "周历" : view === "year" ? "年历" : "月历"}
          </button>
          <button
            className={!calendar ? "chosen" : ""}
            aria-pressed={!calendar}
            onClick={() => setParams({ view, date, layout: "list" })}
          >
            列表
          </button>
        </div>
      )}
      {planned && view === "month" && (
        <select
          className="secondary"
          aria-label="月历内容"
          value={monthFilter}
          onChange={(e) =>
            setParams({
              view,
              date: e.target.value === "future" && date < now ? now : date,
              kind: e.target.value,
            })
          }
        >
          <option value="month">全部事项</option>
          <option value="schedule">只看日程</option>
          <option value="future">未来事项</option>
        </select>
      )}
      {planned && (
        <label className="checkline">
          <input
            type="checkbox"
            checked={showDone}
            onChange={(e) => setShowDone(e.target.checked)}
          />
          显示已完成
        </label>
      )}
    </div>
  );
  return (
    <section className="content-panel planner-page">
      <div className="page-head">
        <h1>计划与待办</h1>
        {view !== "inline" && (
          <>
            <button
              className="icon-btn task-search-toggle"
              aria-label={searching ? "关闭搜索" : "搜索事项"}
              aria-expanded={searching}
              onClick={() => {
                setSearching(!searching);
                if (searching) setQuery("");
              }}
            >
              <Icon name={searching ? "close" : "search"} />
            </button>
            <input
              type="search"
              className="form-input task-search"
              data-open={searching || !!query}
              ref={searchInput}
              onKeyDown={(e) => {
                if (e.key === "Escape" && !e.nativeEvent.isComposing) {
                  e.preventDefault();
                  setSearching(false);
                  setQuery("");
                  e.currentTarget.blur();
                }
              }}
              aria-keyshortcuts="/"
              title="搜索事项（/）"
              aria-label="搜索事项"
              placeholder="搜索事项"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
          </>
        )}
        {!quick && view !== "inline" && (!planned || view === "year") && (
          <button
            className="primary"
            onClick={openCreate}
            disabled={!!busy}
            aria-label={
              planned && view === "year" ? "添加年度目标" : "新建事项"
            }
          >
            <Icon name="plus" />
            {planned && view === "year" ? "年度目标" : "新建事项"}
          </button>
        )}
      </div>
      <div className="planner-workspace">
        <nav className="planner-nav" aria-label="待办清单">
          <div className="planner-tabs" ref={tabs}>
            {shortcuts
              .filter((key) => views[key])
              .map((key) => (
                <button
                  key={key}
                  className={`secondary ${view === key ? "chosen" : ""}`}
                  aria-pressed={view === key}
                  onClick={() => changeView(key)}
                >
                  <span>{views[key]}</span>
                </button>
              ))}
          </div>
          <label className="planner-switch">
            {shortcuts.includes(view) && (
              <span>
                更多
                <Icon name="more" />
              </span>
            )}
            <select
              aria-label="切换清单"
              className={`secondary ${shortcuts.includes(view) ? "" : "chosen"}`}
              value={shortcuts.includes(view) ? "" : view}
              onChange={(e) => changeView(e.target.value)}
            >
              <option disabled value="">
                更多清单
              </option>
              {Object.entries(views)
                .filter(([key]) => !shortcuts.includes(key))
                .map(([key, label]) => (
                  <option key={key} value={key}>
                    {label}
                  </option>
                ))}
            </select>
          </label>
        </nav>
        <div className="planner-content" ref={list}>
          {!planned && toolbar}
          {timeView && !planned && (
            <div className="plan-date-nav">
              <button
                className="icon-btn plan-nav-button"
                aria-label="上一个时间范围"
                onClick={() =>
                  setParams({
                    view,
                    date: shiftPlanDate(view, date, -1),
                    layout: calendar ? "week" : "list",
                  })
                }
              >
                <Icon name="chevron-left" />
              </button>
              <h2>
                {dateLabel}
                {view === "day" && date === now ? " · 今天" : ""}
              </h2>
              <button
                className="icon-btn plan-nav-button"
                aria-label="下一个时间范围"
                onClick={() =>
                  setParams({
                    view,
                    date: shiftPlanDate(view, date, 1),
                    layout: calendar ? "week" : "list",
                  })
                }
              >
                <Icon name="chevron-right" />
              </button>
              <input
                aria-label="查看计划日期"
                type="date"
                className="secondary"
                value={date}
                onChange={(e) => {
                  if (e.target.value)
                    setParams({
                      view,
                      date: e.target.value,
                      layout: calendar ? "week" : "list",
                    });
                }}
              />
              <button
                className="text-button"
                onClick={() =>
                  setParams({
                    view,
                    date: now,
                    layout: calendar ? "week" : "list",
                  })
                }
              >
                回到今天
              </button>
            </div>
          )}
          {quick && (
            <form
              className="quick-task"
              onSubmit={(e) => {
                e.preventDefault();
                void add();
              }}
            >
              <input
                ref={quickInput}
                readOnly={!!busy}
                onKeyDown={(e) => {
                  if (
                    e.key === "Enter" &&
                    (e.nativeEvent.isComposing || e.keyCode === 229)
                  )
                    e.preventDefault();
                }}
                maxLength={512}
                autoComplete="off"
                className="form-input"
                aria-label="新任务标题"
                placeholder="添加事项"
                aria-keyshortcuts="N"
                title="按 N 快速添加，回车保存"
                value={title}
                required
                onChange={(e) => setTitle(e.target.value)}
              />
              <select
                className="secondary"
                aria-label="新任务日期快捷选项"
                disabled={!!busy}
                value={
                  showQuickDate
                    ? "custom"
                    : quickDate === null ||
                        (defaultDay && quickDate === defaultDay)
                      ? "current"
                      : quickDate === now
                        ? "today"
                        : quickDate === tomorrow
                          ? "tomorrow"
                          : "none"
                }
                onChange={(e) => {
                  const value = e.target.value;
                  setShowQuickDate(value === "custom");
                  setQuickDate(
                    value === "current"
                      ? null
                      : value === "today"
                        ? now
                        : value === "tomorrow"
                          ? tomorrow
                          : value === "custom"
                            ? plannedDate || now
                            : "",
                  );
                }}
              >
                <option value="current">{quickLabel}</option>
                {defaultDay !== now && <option value="today">今天</option>}
                {defaultDay !== tomorrow && (
                  <option value="tomorrow">明天</option>
                )}
                {(timeView || view === "today") && (
                  <option value="none">未安排</option>
                )}
                <option value="custom">指定日</option>
              </select>
              {showQuickDate && (
                <input
                  type="date"
                  className="secondary"
                  aria-label="新任务安排日期"
                  disabled={!!busy}
                  required
                  value={plannedDate}
                  onChange={(e) => setQuickDate(e.target.value)}
                />
              )}
              <button
                type="button"
                className="icon-btn quick-options"
                title="设置排期、提醒与说明"
                aria-label="详细设置"
                onClick={openCreate}
                disabled={!!busy}
              >
                <Icon name="sliders" />
              </button>
              <button className="primary" disabled={!title.trim() || !!busy}>
                添加
              </button>
            </form>
          )}
          <ErrorMessage message={error} />

          {dialogAction.notice}
          {planned ? (
            <Planning
              toolbar={toolbar}
              key={view === "month" ? monthFilter : view}
              view={
                view === "month"
                  ? monthFilter
                  : view === "week"
                    ? "week"
                    : "year"
              }
              showDone={showDone}
              date={date}
              now={now}
              query={query}
              open={setEditing}
              navigate={(d) =>
                setParams({
                  view,
                  date: d,
                  ...(view === "month" && monthFilter !== "month"
                    ? { kind: monthFilter }
                    : {}),
                })
              }
              goal={() =>
                create({
                  ...newTask(),
                  period,
                  date: normalizePlanDate(period, date),
                })
              }
            />
          ) : view === "today" ? (
            <Actions open={setEditing} query={query} />
          ) : view === "missed" ||
            view === "reschedule" ||
            (view === "overdue" && mode === "api") ? (
            <Actions key={view} review={view} open={setEditing} query={query} />
          ) : view === "cancelled" ? (
            <InactiveTasks query={query} />
          ) : view === "inline" ? (
            <InlineTodos />
          ) : (
            <>
              {view === "overdue" && (
                <button
                  className="text-button"
                  onClick={() => changeView("missed")}
                >
                  查看错过安排
                </button>
              )}
              <div className="planner-summary">
                <span>
                  {hasMore && "已加载 "} {todo.length} 项待完成
                  {showDone && " · " + done.length + " 项已完成"}
                </span>
                <label className="checkline">
                  <input
                    type="checkbox"
                    ref={doneToggle}
                    checked={showDone}
                    onChange={(e) => setShowDone(e.target.checked)}
                  />
                  显示已完成
                </label>
              </div>
              {view === "week" && calendar ? (
                <WeekPlanner
                  tasks={rows.filter((t) => !t.done || showDone)}
                  date={date}
                  now={now}
                  row={row}
                  disabled={!!busy}
                  onAdd={addDay}
                  onMove={(task, day) =>
                    dragged.current &&
                    taskKey(dragged.current) === taskKey(task) &&
                    void save({
                      type: "task.patch",
                      task: dragged.current,
                      fields: { period: "day", date: day },
                    })
                  }
                />
              ) : (
                <>
                  {[...grouped].map(([label, tasks]) => (
                    <section className="task-group" key={label}>
                      <h3>{label}</h3>
                      {tasks.map((t) => row(t))}
                    </section>
                  ))}
                  {!hasMore &&
                    !grouped.size &&
                    (!listed.active || listed.result) && (
                      <Empty>
                        {query
                          ? "没有找到匹配的事项。"
                          : "当前清单没有待完成事项，可以在上方添加。"}
                      </Empty>
                    )}
                </>
              )}
            </>
          )}
          {listed.active ? listed.controls : !custom && <MoreTasks />}
          {mode === "api" && <ReminderPanel />}
        </div>
      </div>
      {creating && (
        <CreateTask
          initial={creating}
          close={(ok) => {
            create(undefined);
            if (ok) {
              setTitle("");
              setQuickDate(null);
              setShowQuickDate(false);
            }
          }}
        />
      )}
      {editing && (
        <TaskDialog
          key={taskKey(editing)}
          task={editing}
          onUndo={dialogAction.setUndo}
          onClose={() => {
            if (taskId) {
              // 先清除链接参数，避免关闭时的 effect 按旧地址再打开一次。
              const next = new URLSearchParams(params);
              next.delete("task");
              setParams(next, { replace: true, flushSync: true });
            }
            setEditing(null);
          }}
        />
      )}
    </section>
  );
}

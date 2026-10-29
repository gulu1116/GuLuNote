import { useEffect, useState } from "react";
import { useSearchParams, useNavigate } from "react-router-dom";
import { useLibrary } from "../data/context";
import { type Task, today, uid } from "../data/types";
import {
  taskInView,
  taskPeriod,
  normalizePlanDate,
  taskOverdue,
  displayPlanLabel,
  shiftPlanDate,
} from "../lib/domain";
import {
  Icon,
  Modal,
  PageHead,
  ErrorMessage,
  Empty,
} from "../components/Primitives";
function TaskDialog({ task, onClose }: { task: Task; onClose: () => void }) {
  const { data, run } = useLibrary();
  const [draft, setDraft] = useState(task),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [deleting, setDeleting] = useState(false);
  return (
    <Modal
      side
      confirmDiscard
      title="任务详情"
      onClose={onClose}
      footer={
        <>
          <button
            className="text-button danger"
            disabled={!data!.tasks.some((t) => t.id === task.id) || busy}
            onClick={() => setDeleting(true)}
          >
            删除事项
          </button>
          <button
            className="primary"
            disabled={busy || !draft.title.trim()}
            onClick={async () => {
              setBusy(true);
              try {
                await run({
                  type: "task.save",
                  task: {
                    ...draft,
                    title: draft.title.trim(),
                    date: normalizePlanDate(draft.period, draft.date),
                  },
                });
                onClose();
              } catch (e) {
                setError((e as Error).message);
              } finally {
                setBusy(false);
              }
            }}
          >
            保存事项
          </button>
        </>
      }
    >
      <ErrorMessage message={error} />
      {deleting ? (
        <>
          <p>删除“{task.title}”？关联的笔记会保留。</p>
          <button className="secondary" onClick={() => setDeleting(false)}>
            取消
          </button>{" "}
          <button
            className="danger-button"
            onClick={async () => {
              try {
                await run({ type: "task.delete", id: task.id });
                onClose();
              } catch (e) {
                setError((e as Error).message);
              }
            }}
          >
            确认删除
          </button>
        </>
      ) : (
        <>
          <label>
            标题
            <input
              className="form-input"
              value={draft.title}
              placeholder="想做的一件小事"
              onChange={(e) => setDraft({ ...draft, title: e.target.value })}
            />
          </label>
          <label>
            说明
            <textarea
              className="form-input"
              value={draft.description}
              placeholder="补充一点信息（可选）"
              onChange={(e) =>
                setDraft({ ...draft, description: e.target.value })
              }
            />
          </label>
          <div className="field-pair">
            <label>
              计划
              <select
                className="form-input"
                value={draft.period}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    period: e.target.value as Task["period"],
                    date: normalizePlanDate(
                      e.target.value,
                      draft.date || today(data!.preferences.timezone),
                    ),
                  })
                }
              >
                {[
                  ["none", "尚未安排"],
                  ["day", "某一天"],
                  ["week", "某一周的目标"],
                  ["month", "某个月的目标"],
                  ["year", "某一年的目标"],
                ].map(([k, t]) => (
                  <option value={k} key={k}>
                    {t}
                  </option>
                ))}
              </select>
            </label>
            <label>
              截止日期
              <input
                className="form-input"
                type="date"
                value={draft.due}
                onChange={(e) => setDraft({ ...draft, due: e.target.value })}
              />
            </label>
          </div>
          {draft.period !== "none" && (
            <label>
              {draft.period === "day" ? "安排日期" : "选择目标所属的时间"}
              <input
                className="form-input"
                type="date"
                value={draft.date}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    date: normalizePlanDate(draft.period, e.target.value),
                  })
                }
              />
            </label>
          )}
          <label>
            关联笔记（可选）
            <select
              className="form-input"
              value={draft.noteId}
              onChange={(e) => setDraft({ ...draft, noteId: e.target.value })}
            >
              <option value="">不关联</option>
              {draft.noteId &&
                !data!.notes.some((n) => n.id === draft.noteId) && (
                  <option value={draft.noteId}>
                    关联笔记已删除（可重新选择）
                  </option>
                )}
              {data!.notes.map((n) => (
                <option key={n.id} value={n.id}>
                  {n.title}
                </option>
              ))}
            </select>
          </label>
          <p className="inline-note">
            安排：{displayPlanLabel(draft.period, draft.date)}
            。截止日期表示最晚完成时间，改期不会自动修改截止日期。
          </p>
        </>
      )}
    </Modal>
  );
}
export function Planner() {
  const { data, run } = useLibrary();
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const views: Record<string, string> = {
    day: "今天",
    week: "本周",
    month: "本月",
    year: "今年",
    long: "未安排",
    overdue: "逾期",
    all: "全部",
  };
  const requestedView = params.get("view") || "day";
  const view = requestedView in views ? requestedView : "day";
  const now = today(data!.preferences.timezone);
  const requestedDate = params.get("date") || now;
  const date =
    /^\d{4}-\d{2}-\d{2}$/.test(requestedDate) &&
    normalizePlanDate("day", requestedDate) === requestedDate
      ? requestedDate
      : now;
  const [query, setQuery] = useState(""),
    [editing, setEditing] = useState<Task | null>(null),
    [showDone, setShowDone] = useState(false),
    [busy, setBusy] = useState("");
  const taskId = params.get("task");
  useEffect(() => {
    if (taskId) setEditing(data!.tasks.find((t) => t.id === taskId) || null);
  }, [taskId, data]);
  const [title, setTitle] = useState(""),
    [quickDate, setQuickDate] = useState<string | null>(null),
    [showQuickDate, setShowQuickDate] = useState(false),
    [error, setError] = useState("");
  const changeView = (next: string) => {
    setParams({ view: next, date });
    setQuickDate(null);
    setShowQuickDate(false);
  };
  const timeView = ["day", "week", "month", "year"].includes(view);
  const period = (timeView ? view : "none") as Task["period"];
  const dateLabel = timeView ? displayPlanLabel(view, date) : views[view];
  const plannedDate = quickDate === null ? (timeView ? date : "") : quickDate;
  const plannedPeriod = plannedDate
    ? quickDate === null && timeView
      ? period
      : "day"
    : "none";
  const tomorrow = shiftPlanDate("day", now, 1);
  const overdueCount = data!.tasks.filter((t) => taskOverdue(t, now)).length;
  const rows = data!.tasks
    .filter(
      (t) =>
        taskInView(t, view, date, now) &&
        `${t.title} ${t.description}`
          .toLocaleLowerCase()
          .includes(query.trim().toLocaleLowerCase()),
    )
    .sort(
      (a, b) =>
        (a.due || a.date || "9999").localeCompare(b.due || b.date || "9999") ||
        a.title.localeCompare(b.title),
    );
  const todo = rows.filter((t) => !t.done),
    done = rows.filter((t) => t.done);
  const save = async (task: Task) => {
    setBusy(task.id);
    setError("");
    try {
      await run({ type: "task.save", task });
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };
  const add = async () => {
    if (!title.trim() || busy) return;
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
      await run({ type: "task.save", task });
      setTitle("");
      setQuickDate(null);
      setShowQuickDate(false);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };
  const row = (t: Task) => (
    <div className={`planner-item ${t.done ? "done" : ""}`} key={t.id}>
      <button
        className="check"
        aria-label={`${t.done ? "撤销完成" : "完成"}${t.title}`}
        aria-pressed={t.done}
        disabled={busy === t.id}
        onClick={() => void save({ ...t, done: !t.done })}
      >
        {t.done && <Icon name="check" />}
      </button>
      <div className="task-main">
        <button
          className="text-button task-title"
          onClick={() => setEditing(t)}
        >
          {t.title}
        </button>
        <p>
          {displayPlanLabel(t.period, t.date)}
          {t.due && ` · 截止 ${displayPlanLabel("day", t.due)}`}{" "}
          {taskOverdue(t, now) && <span className="overdue-label">已逾期</span>}
          {!t.done && t.due === now && (
            <span className="overdue-label">今天到期</span>
          )}
        </p>
        {t.noteId && (
          <button
            className="text-button"
            onClick={() => navigate("/notes/" + t.noteId)}
          >
            关联笔记
          </button>
        )}
      </div>
      <button
        className="secondary task-details-button"
        aria-label={`编辑${t.title}`}
        onClick={() => setEditing(t)}
      >
        详情 / 改期
      </button>
    </div>
  );
  const grouped = new Map<string, Task[]>();
  for (const t of todo) {
    const key = taskOverdue(t, now)
      ? "逾期"
      : t.period === "none"
        ? "未安排"
        : displayPlanLabel(t.period, t.date);
    grouped.set(key, [...(grouped.get(key) || []), t]);
  }
  return (
    <section className="content-panel planner-page">
      <PageHead
        kicker=""
        title="计划与待办"
        description="记下要做的事，再逐步安排。"
      />
      <div className="filter-row">
        {Object.entries(views).map(([key, label]) => (
          <button
            key={key}
            className={`secondary ${view === key ? "chosen" : ""}`}
            aria-pressed={view === key}
            onClick={() => changeView(key)}
          >
            {label}
          </button>
        ))}
        <input
          className="form-input task-search"
          aria-label="搜索事项"
          placeholder="搜索事项"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
      </div>
      {timeView && (
        <div className="plan-date-nav">
          <button
            className="icon-btn plan-nav-button"
            aria-label="上一个时间范围"
            onClick={() =>
              setParams({ view, date: shiftPlanDate(view, date, -1) })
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
              setParams({ view, date: shiftPlanDate(view, date, 1) })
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
              if (e.target.value) setParams({ view, date: e.target.value });
            }}
          />
          <button
            className="text-button"
            onClick={() => setParams({ view, date: now })}
          >
            回到今天
          </button>
        </div>
      )}
      {overdueCount > 0 && view !== "overdue" && (
        <p className="overdue-notice" role="status">
          有 {overdueCount} 项已逾期，可打开任务详情重新安排。
          <button className="text-button" onClick={() => changeView("overdue")}>
            查看逾期事项
          </button>
        </p>
      )}
      <form
        className="quick-task"
        onSubmit={(e) => {
          e.preventDefault();
          void add();
        }}
      >
        <input
          autoComplete="off"
          className="form-input"
          aria-label="新任务标题"
          placeholder="添加任务，输入后回车"
          value={title}
          required
          onChange={(e) => setTitle(e.target.value)}
        />
        <select
          className="secondary"
          aria-label="新任务日期快捷选项"
          value={
            showQuickDate
              ? "custom"
              : quickDate === null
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
          <option value="current">{timeView ? "当前安排" : "未安排"}</option>
          <option value="today">今天</option>
          <option value="tomorrow">明天</option>
          <option value="none">不安排日期</option>
          <option value="custom">选择日期…</option>
        </select>
        {showQuickDate && (
          <input
            type="date"
            className="secondary"
            aria-label="新任务安排日期"
            value={plannedDate}
            onChange={(e) => setQuickDate(e.target.value)}
          />
        )}
        <button className="primary" disabled={!title.trim() || !!busy}>
          添加
        </button>
      </form>
      <p className="inline-note">
        添加到：{displayPlanLabel(plannedPeriod, plannedDate)}
        。截止日期、说明和关联笔记可在任务详情中补充。
      </p>
      <ErrorMessage message={error} />
      {[...grouped].map(([label, tasks]) => (
        <section className="task-group" key={label}>
          <h3>{label}</h3>
          {tasks.map(row)}
        </section>
      ))}
      {!todo.length && <Empty>没有符合当前条件的未完成事项。</Empty>}
      <button
        className="text-button"
        aria-expanded={showDone}
        onClick={() => setShowDone(!showDone)}
      >
        {showDone ? "收起" : "展开"}已完成 {done.length} 项
      </button>
      {showDone && (
        <section className="completed-tasks" aria-label="已完成事项">
          {done.map(row)}
        </section>
      )}
      {editing && (
        <TaskDialog
          task={editing}
          onClose={() => {
            setEditing(null);
            if (taskId) {
              const next = new URLSearchParams(params);
              next.delete("task");
              setParams(next, { replace: true });
            }
          }}
        />
      )}
    </section>
  );
}

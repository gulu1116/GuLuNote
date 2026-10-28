import { useState } from "react";
import { useSearchParams, useNavigate } from "react-router-dom";
import { useLibrary } from "../data/context";
import { type Task, today, uid } from "../data/types";
import { taskInView, taskPeriod, normalizePlanDate } from "../lib/domain";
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
      title="添加或编辑事项"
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
            disabled={busy}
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
                  ["none", "未定日期"],
                  ["day", "日计划"],
                  ["week", "周计划"],
                  ["month", "月计划"],
                  ["year", "年度计划"],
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
              计划日期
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
            计划日期与截止日期分别保存。不要求选择工作、学习或生活分区。
          </p>
        </>
      )}
    </Modal>
  );
}
export function Planner() {
  const { data, run } = useLibrary();
  const [params, setParams] = useSearchParams();
  const navigate = useNavigate();
  const views: Record<string, string> = {
    day: "今天",
    week: "本周",
    month: "本月",
    year: "今年",
    long: "长期",
    all: "全部",
  };
  const view = params.get("view") || "day";
  const [query, setQuery] = useState("");
  const [date, setDate] = useState(() => today(data!.preferences.timezone)),
    [editing, setEditing] = useState<Task | null>(null),
    [showDone, setShowDone] = useState(false),
    [busy, setBusy] = useState<string | null>(null);
  const tasks = data!.tasks.filter(
    (t) =>
      taskInView(t, view, date) &&
      `${t.title} ${t.description}`
        .toLocaleLowerCase()
        .includes(query.trim().toLocaleLowerCase()),
  );
  const add = () =>
    setEditing({
      id: uid(),
      title: "",
      description: "",
      period: ["day", "week", "month", "year"].includes(view)
        ? (view as Task["period"])
        : "none",
      date: normalizePlanDate(view, date),
      due: "",
      done: false,
      noteId: "",
    });
  return (
    <section className="content-panel glass">
      <PageHead
        kicker="A LITTLE EACH DAY"
        title="把想做的事，慢慢安排"
        description="今日安排与长期事项各有位置。"
        action={
          <button className="primary" onClick={add}>
            <Icon name="plus" />
            添加事项
          </button>
        }
      />
      <div className="filter-row">
        <input
          className="form-input"
          aria-label="搜索事项"
          placeholder="搜索事项标题或说明"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
        {Object.entries(views).map(([k, t]) => (
          <button
            key={k}
            className={`secondary ${view === k ? "chosen" : ""}`}
            aria-pressed={view === k}
            onClick={() => setParams({ view: k })}
          >
            {t}
          </button>
        ))}
        {!["all", "long"].includes(view) && (
          <input
            className="secondary date-filter"
            aria-label="查看计划日期"
            type="date"
            value={date}
            onChange={(e) =>
              setDate(e.target.value || today(data!.preferences.timezone))
            }
          />
        )}
      </div>
      <div className="planner-grid">
        <div>
          <h2 className="section-heading">{views[view] || "全部"}的安排</h2>
          {tasks
            .filter((t) => showDone || !t.done)
            .map((t) => (
              <div
                className={`planner-item ${t.done ? "done" : ""}`}
                key={t.id}
              >
                <button
                  className="check"
                  aria-label={`${t.done ? "撤销完成" : "完成"}${t.title}`}
                  aria-pressed={t.done}
                  disabled={busy === t.id}
                  onClick={async () => {
                    setBusy(t.id);
                    try {
                      await run({
                        type: "task.save",
                        task: { ...t, done: !t.done },
                      });
                    } catch {
                    } finally {
                      setBusy(null);
                    }
                  }}
                >
                  {t.done && <Icon name="check" />}
                </button>
                <div>
                  <strong>{t.title}</strong>
                  <p>
                    {taskPeriod(t)}
                    {t.date && ` · ${t.date}`}
                    {t.due && ` · 截止 ${t.due}`}
                  </p>
                  {t.noteId &&
                    (data!.notes.some((n) => n.id === t.noteId) ? (
                      <button
                        className="text-button"
                        onClick={() => navigate("/notes/" + t.noteId)}
                      >
                        查看关联笔记
                      </button>
                    ) : (
                      <small>关联笔记已删除</small>
                    ))}
                </div>
                <button className="text-button" onClick={() => setEditing(t)}>
                  编辑
                </button>
              </div>
            ))}
          {!tasks.some((t) => showDone || !t.done) && (
            <Empty>这个时间范围还没有安排。</Empty>
          )}
          <button
            className="text-button"
            onClick={() => setShowDone(!showDone)}
          >
            {showDone ? "收起" : "展开"}已完成{" "}
            {tasks.filter((t) => t.done).length} 项
          </button>
        </div>
        <aside className="quiet-card">
          <h2>长期待办</h2>
          {data!.tasks
            .filter((t) => !t.done && t.period !== "day")
            .map((t) => (
              <div key={t.id}>
                <p>{t.title}</p>
                <small>{taskPeriod(t)}</small>
                <hr />
              </div>
            ))}
          <p className="inline-note">
            长期计划不会自动塞进今天。计划日期与截止日期分别设置。
          </p>
        </aside>
      </div>
      {editing && (
        <TaskDialog task={editing} onClose={() => setEditing(null)} />
      )}
    </section>
  );
}

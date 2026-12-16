import { taskKey } from "../data/tasks";
import { useState, type ReactNode } from "react";
import type { Task } from "../data/types";
import { normalizePlanDate, shiftPlanDate, taskWeekDay } from "../lib/domain";
import { Icon } from "./Primitives";
export function WeekPlanner({
  tasks,
  date,
  now,
  row,
  onAdd,
  onMove,
  disabled,
}: {
  tasks: Task[];
  date: string;
  now: string;
  row: (task: Task, day?: string) => ReactNode;
  onAdd: (day: string, title: string) => Promise<boolean>;
  onMove: (task: Task, day: string) => void;
  disabled: boolean;
}) {
  const start = normalizePlanDate("week", date);
  const days = Array.from({ length: 7 }, (_, i) =>
    shiftPlanDate("day", start, i),
  );
  const [adding, setAdding] = useState("");
  const [draft, setDraft] = useState("");
  const [dragDay, setDragDay] = useState("");
  const goals = tasks.filter((t) => !taskWeekDay(t, date));
  return (
    <div className="week-planner">
      <p className="inline-note week-help">
        点击事项查看详情；拖动可调整安排日期，截止日期保持不变。
      </p>
      <div
        className="week-scroll"
        tabIndex={0}
        aria-label="每周日程，可横向滚动"
      >
        <div className="week-grid" aria-label="一周日程">
          {days.map((day, i) => {
            const items = tasks.filter((t) => taskWeekDay(t, date) === day);
            return (
              <section
                key={day}
                className={`week-day ${day === now ? "is-today" : ""} ${dragDay === day ? "drop-ready" : ""}`}
                aria-label={day}
                onDragOver={(e) => {
                  if (
                    !disabled &&
                    e.dataTransfer.types.includes("application/x-gulunote-task")
                  ) {
                    e.preventDefault();
                    e.dataTransfer.dropEffect = "move";
                    setDragDay(day);
                  }
                }}
                onDragLeave={(e) => {
                  if (!e.currentTarget.contains(e.relatedTarget as Node))
                    setDragDay("");
                }}
                onDrop={(e) => {
                  e.preventDefault();
                  setDragDay("");
                  const t = tasks.find(
                    (t) =>
                      taskKey(t) ===
                      e.dataTransfer.getData("application/x-gulunote-task"),
                  );
                  if (t && !disabled) onMove(t, day);
                }}
              >
                <header>
                  <span>周{["一", "二", "三", "四", "五", "六", "日"][i]}</span>
                  <strong>
                    {Number(day.slice(5, 7))}/{Number(day.slice(8))}
                  </strong>
                  {day === now && <small>今天</small>}
                  <small className="week-count">
                    {items.filter((t) => !t.done).length} 项
                  </small>
                </header>
                <div className="week-day-tasks">
                  {items.map((t) => row(t, day))}
                  {!items.length && <p className="week-empty">暂无安排</p>}
                </div>
                {adding === day ? (
                  <form
                    className="week-quick-add"
                    onSubmit={async (e) => {
                      e.preventDefault();
                      if (await onAdd(day, draft)) {
                        setDraft("");
                        setAdding("");
                      }
                    }}
                  >
                    <input
                      className="form-input"
                      autoFocus
                      aria-label={`${day} 的新事项`}
                      placeholder="输入事项"
                      maxLength={512}
                      value={draft}
                      disabled={disabled}
                      onChange={(e) => setDraft(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === "Escape") {
                          setAdding("");
                          setDraft("");
                        }
                      }}
                    />
                    <div className="action-row">
                      <button
                        className="primary"
                        disabled={disabled || !draft.trim()}
                      >
                        添加
                      </button>
                      <button
                        type="button"
                        className="text-button"
                        disabled={disabled}
                        onClick={() => {
                          setAdding("");
                          setDraft("");
                        }}
                      >
                        取消
                      </button>
                    </div>
                  </form>
                ) : (
                  <button
                    className="text-button"
                    aria-label={`添加 ${day} 的事项`}
                    disabled={disabled}
                    onClick={() => {
                      setAdding(day);
                      setDraft("");
                    }}
                  >
                    <Icon name="plus" />
                    添加事项
                  </button>
                )}
              </section>
            );
          })}
        </div>
      </div>
      <section className="week-goals" aria-label="本周目标">
        <h3>
          本周目标 <small>尚未安排到具体日期 · 可拖到上方日期</small>
        </h3>
        {goals.length ? (
          goals.map((t) => row(t))
        ) : (
          <p className="inline-note">
            通过上方输入框添加周目标，或在事项详情中调整安排。
          </p>
        )}
      </section>
    </div>
  );
}

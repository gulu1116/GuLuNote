import type { ReactNode } from "react";
import type { Task } from "../data/types";
import { normalizePlanDate, shiftPlanDate, taskInView } from "../lib/domain";
import { Icon } from "./Primitives";

export function WeekPlanner({
  tasks,
  date,
  now,
  row,
  onAdd,
  disabled,
}: {
  tasks: Task[];
  date: string;
  now: string;
  row: (task: Task, day?: string) => ReactNode;
  onAdd: (day: string) => void;
  disabled: boolean;
}) {
  const start = normalizePlanDate("week", date);
  const days = Array.from({ length: 7 }, (_, i) =>
    shiftPlanDate("day", start, i),
  );
  const goals = tasks.filter(
    (t) => !days.some((day) => taskInView(t, "day", day, "")),
  );
  return (
    <div className="week-planner">
      <div className="week-grid" aria-label="一周日程">
        {days.map((day, i) => {
          const items = tasks.filter((t) => taskInView(t, "day", day, ""));
          return (
            <section
              className={`week-day ${day === now ? "is-today" : ""}`}
              key={day}
              aria-label={day}
            >
              <header>
                <span>周{["一", "二", "三", "四", "五", "六", "日"][i]}</span>
                <strong>
                  {Number(day.slice(5, 7))}/{Number(day.slice(8))}
                </strong>
                {day === now && <small>今天</small>}
              </header>
              <div className="week-day-tasks">
                {items.map((t) => row(t, day))}
                {!items.length && <p className="week-empty">暂无事项</p>}
              </div>
              <button
                className="text-button"
                aria-label={`添加 ${day} 的事项`}
                disabled={disabled}
                onClick={() => onAdd(day)}
              >
                <Icon name="plus" />
                添加事项
              </button>
            </section>
          );
        })}
      </div>
      <section className="week-goals" aria-label="本周目标">
        <h3>
          本周目标 <small>尚未指定到某一天</small>
        </h3>
        {goals.length ? (
          goals.map((t) => row(t))
        ) : (
          <p className="inline-note">
            周目标会显示在这里，也可以在详情中安排到具体日期。
          </p>
        )}
      </section>
      <p className="inline-note">
        安排日期和截止日期不同时，会在对应两天分别标注；勾选其中一处即可完成同一事项。
      </p>
    </div>
  );
}

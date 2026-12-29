import { ReminderEditor, reminderError } from "./Reminders";
import { useState } from "react";
import { type Task, today, uid } from "../data/types";
import { displayPlanLabel } from "../lib/domain";
import { taskRequest, type TaskCommand } from "../data/tasks";
import { write } from "../data/session";
import { useLibrary } from "../data/context";
import {
  dayOf,
  endOf,
  labelTime,
  offsets,
  timingError,
} from "../lib/task-time";
import { Modal, ErrorMessage } from "./Primitives";
import { ask } from "../lib/confirm";

type Patch = Extract<TaskCommand, { type: "task.patch" }>;
export async function confirmSchedule(c: Patch) {
  const request = taskRequest(c);
  const preview = await write(request.path + "/schedule-preview", request.body);
  const before = preview.before,
    after = preview.after;
  if (
    preview.required &&
    !(await ask({
      title: "调整安排",
      message: c.archive
        ? "归档旧安排日 " + before.plan_start + "，改用计划开始。"
        : c.restoreEvent
          ? "恢复原安排日 " + after.plan_start + "。"
          : "将清除原开始 " + labelTime(before.start_at) + "。",
      detail: [
        "调整后：开始 " +
          (labelTime(after.start_at) || "无") +
          " · 结束 " +
          (labelTime(after.end_at) || "无"),
        ...(c.task.reminders?.length
          ? ["相对提醒随排期更新，取消时间将移除对应提醒。固定提醒时间不变。"]
          : []),
      ],
      confirm: "确认保存",
    }))
  )
    return false;
  c.previewToken = preview.preview_token;
  return true;
}

function Boundary({
  label,
  value,
  zone,
  start,
  change,
}: {
  label: string;
  value: string;
  zone: string;
  start: boolean;
  change: (value: string) => void;
}) {
  const day = dayOf(value),
    clock = value.slice(11, 16);
  const options = offsets(value.slice(0, 16), zone);
  function update(d: string, h: string) {
    const local = d + "T" + h;
    change(!d || !h ? d : (offsets(local, zone)[0] ?? local));
  }
  return (
    <div className="task-boundary">
      <label>
        {label}
        <input
          className="form-input"
          type="date"
          min="1000-01-01"
          max="9998-12-31"
          value={day}
          onChange={(e) =>
            update(e.target.value, clock || (start ? "09:00" : ""))
          }
        />
      </label>
      <label>
        {start ? "开始时刻" : "结束时刻"}
        <input
          className="form-input"
          type="time"
          value={clock}
          onChange={(e) => update(day || today(zone), e.target.value)}
        />
      </label>
      {(!day || clock) && (
        <button
          type="button"
          className="text-button"
          onClick={() => update(day || today(zone), "")}
        >
          {day ? "仅日期" : "设为今天"}
        </button>
      )}
      {value && (
        <button
          type="button"
          className="text-button"
          onClick={() => change("")}
        >
          清除{start ? "开始" : "结束"}
        </button>
      )}
      {options.length > 1 && (
        <select
          aria-label={label + "时区偏移"}
          value={value}
          onChange={(e) => change(e.target.value)}
        >
          {options.map((v) => (
            <option key={v} value={v}>
              UTC{v.slice(16)}
            </option>
          ))}
        </select>
      )}
    </div>
  );
}

export function Timing({
  draft,
  set,
}: {
  draft: Task;
  set: (v: Task) => void;
}) {
  const zone = useLibrary().data!.preferences?.timezone || "Asia/Shanghai";
  const error = timingError(draft, zone);
  return (
    <div className="timing">
      <div className="timing-options">
        <label>
          工作状态
          <select
            className="form-input"
            disabled={draft.done}
            value={draft.status || "Doing"}
            onChange={(e) =>
              set({
                ...draft,
                status: (e.target.value || "Doing") as Task["status"],
              })
            }
          >
            <option value="Doing">进行中</option>
            <option value="Todo">待处理</option>
            {draft.done && <option value="Done">已完成</option>}
          </select>
        </label>
        <label>
          事项类型
          <select
            className="form-input"
            value={draft.taskType || "todo"}
            onChange={(e) =>
              set({ ...draft, taskType: e.target.value as Task["taskType"] })
            }
          >
            <option value="todo">待办</option>
            <option value="schedule">日程</option>
          </select>
        </label>
        <label>
          优先级
          <select
            className="form-input"
            value={draft.priority || "normal"}
            onChange={(e) =>
              set({ ...draft, priority: e.target.value as Task["priority"] })
            }
          >
            <option value="low">低</option>
            <option value="normal">普通</option>
            <option value="high">高</option>
          </select>
        </label>
      </div>
      <Boundary
        start
        label="计划开始"
        value={draft.startAt || ""}
        zone={zone}
        change={(startAt) => set({ ...draft, startAt })}
      />
      <Boundary
        start={false}
        label="截止日期"
        value={endOf(draft)}
        zone={zone}
        change={(endAt) =>
          set({ ...draft, endAt, due: endAt.length === 10 ? endAt : "" })
        }
      />
      {error && <p role="alert">{error}</p>}
      {draft.period === "day" && draft.startAt && (
        <p>保存前将请你确认归档旧安排日。</p>
      )}
      {draft.taskType === "schedule" && !draft.startAt && endOf(draft) && (
        <p>按结束定位</p>
      )}
      <small>
        {zone} · 日期截止含当天，手填 00:00 为精确零点。切换类型保留排期和关联。
      </small>
      {!draft.done && (
        <ReminderEditor
          target={draft}
          change={(reminders) => set({ ...draft, reminders })}
        />
      )}
    </div>
  );
}

export function CreateTask({
  initial,
  close,
}: {
  initial: Task;
  close: (created: boolean) => void;
}) {
  const { data, runTask } = useLibrary(),
    [draft, set] = useState(initial),
    [busy, wait] = useState(false),
    [error, fail] = useState("");
  const [scope] = useState(data!.taskScope);
  async function save() {
    if (
      busy ||
      !draft.title.trim() ||
      reminderError(draft, data!.preferences?.timezone || "Asia/Shanghai") ||
      timingError(draft, data!.preferences?.timezone || "Asia/Shanghai")
    )
      return;
    wait(true);
    try {
      await runTask({
        type: "task.create",
        task: { ...draft, title: draft.title.trim() },
        scope,
      });
      close(true);
    } catch (e) {
      fail((e as Error).message);
    } finally {
      wait(false);
    }
  }
  return (
    <Modal
      title="新建事项"
      onClose={() => {
        if (!busy) close(false);
      }}
      confirmDiscard
      footer={
        <button
          className="primary"
          disabled={
            busy ||
            !draft.title.trim() ||
            !!reminderError(
              draft,
              data!.preferences?.timezone || "Asia/Shanghai",
            ) ||
            !!timingError(draft, data!.preferences?.timezone || "Asia/Shanghai")
          }
          onClick={() => void save()}
        >
          创建事项
        </button>
      }
    >
      <label>
        标题
        <input
          autoFocus
          disabled={busy}
          className="form-input"
          onKeyDown={(e) => {
            if (
              e.key === "Enter" &&
              !e.nativeEvent.isComposing &&
              e.keyCode !== 229
            ) {
              e.preventDefault();
              void save();
            }
          }}
          maxLength={512}
          value={draft.title}
          onChange={(e) => set({ ...draft, title: e.target.value })}
        />
      </label>
      {draft.period !== "none" && (
        <p>
          {displayPlanLabel(draft.period, draft.date)}目标{" "}
          <button
            className="text-button"
            disabled={busy}
            onClick={() => set({ ...draft, period: "none", date: "" })}
          >
            移除目标日期
          </button>
        </p>
      )}
      <details
        className="task-options"
        open={
          !!(
            initial.startAt?.includes("T") ||
            initial.taskType === "schedule" ||
            endOf(initial) ||
            initial.description
          )
        }
      >
        <summary>
          {draft.startAt && (
            <span>
              {draft.startAt === today(data!.preferences.timezone)
                ? "今天"
                : labelTime(draft.startAt).slice(0, 16)}
            </span>
          )}
          排期、提醒与说明
        </summary>
        <fieldset disabled={busy}>
          <Timing draft={draft} set={set} />
          <label>
            说明
            <textarea
              className="form-input"
              value={draft.description}
              onChange={(e) => set({ ...draft, description: e.target.value })}
            />
          </label>
        </fieldset>
      </details>
      <ErrorMessage message={error} />
    </Modal>
  );
}
export const newTask = (title = "", startAt = ""): Task => ({
  id: uid(),
  title,
  startAt,
  endAt: "",
  description: "",
  period: "none",
  date: "",
  due: "",
  noteId: "",
  done: false,
  status: "Doing",
  priority: "normal",
  taskType: "todo",
});

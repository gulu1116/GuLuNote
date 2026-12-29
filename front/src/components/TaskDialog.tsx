import { reminderError } from "./Reminders";
import { Link } from "react-router-dom";
import { Timing, confirmSchedule } from "./Timing";
import {
  dayOf,
  endOf,
  labelTime,
  normalizeTask,
  timingError,
} from "../lib/task-time";
import { PropertiesPanel } from "./PropertiesPanel";
import { TaskSources } from "./TaskSources";
import {
  rememberTaskSource,
  taskDiff,
  taskLinks,
  readTask,
  type TaskCommand,
} from "../data/tasks";
import { sameScope } from "../data/operations";
import { api, capabilities } from "../data/session";
import { useState, useEffect } from "react";
import { useLibrary } from "../data/context";
import { type Task, today } from "../data/types";
import { normalizePlanDate, displayPlanLabel } from "../lib/domain";
import { ask, askText } from "../lib/confirm";
import { Modal, ErrorMessage, discardChanges } from "./Primitives";
export function TaskDialog({
  task,
  onClose,
  onUndo,
}: {
  task: Task;
  onClose: () => void;
  onUndo?: (t: Task) => void;
}) {
  return (
    <TaskEditor
      key={JSON.stringify([
        task.scope?.library_id,
        task.scope?.library_epoch,
        task.id,
      ])}
      task={task}
      onUndo={onUndo}
      onClose={onClose}
    />
  );
}

function TaskEditor({
  task,
  onClose,
  onUndo,
}: {
  task: Task;
  onClose: () => void;
  onUndo?: (t: Task) => void;
}) {
  const { data, runTask, mode, disconnected, accessDenied } = useLibrary();
  useEffect(() => {
    rememberTaskSource("task", task.scope, task.id);
  }, [task]);
  const zone = data!.preferences?.timezone || "Asia/Shanghai";
  const currentDay = today(zone);
  const [base, setBase] = useState<Task>(() => normalizeTask(task, zone)),
    [draft, setDraft] = useState<Task>(base);
  const [add, setAdd] = useState<string[]>([]),
    [remove, setRemove] = useState<string[]>([]);
  const [undo, setUndo] = useState<string[]>([]);
  const [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  const [choice, setChoice] = useState(false),
    [confirm, setConfirm] = useState(false);
  const [latest, setLatest] = useState<Task | null>();
  const current = data!.tasks.find((t) => t.id === task.id);
  const wrongScope = !sameScope(base.scope, data!.taskScope);
  const [listed] = useState(!!current);
  function readable(row?: Task | null): row is Task {
    return (
      !!row &&
      row.id === base.id &&
      !!base.scope?.library_id &&
      !!base.scope.library_epoch &&
      sameScope(row.scope, base.scope) &&
      typeof row.title === "string" &&
      !!row.title.trim() &&
      typeof row.description === "string" &&
      typeof row.editToken === "string" &&
      !!row.editToken &&
      /^\d+$/.test(row.revision ?? "") &&
      [row.remark, row.next_step].every(
        (v) => v === null || typeof v === "string",
      )
    );
  }
  // A detail opened outside the current page still has its own signed row.
  const unavailable =
    mode === "api" &&
    !!base.editToken &&
    (wrongScope ||
      disconnected ||
      accessDenied ||
      latest === null ||
      (!current && listed) ||
      (current && !readable(current)));
  let newest: Task | undefined;
  if (!unavailable) {
    for (const candidate of [task, base, current, latest]) {
      if (
        readable(candidate) &&
        (!newest || BigInt(candidate.revision!) >= BigInt(newest.revision!))
      )
        newest = candidate;
    }
  }
  const comparison = newest;
  const stale = !!(
    wrongScope ||
    unavailable ||
    (mode === "api" && base.editToken && !comparison) ||
    (comparison &&
      (comparison.revision !== base.revision ||
        comparison.editToken !== base.editToken))
  );
  async function readConflict() {
    if (mode !== "api") return;
    setLatest(null);
    try {
      const row = readTask(await api("/tasks/" + encodeURIComponent(base.id)));
      if (readable(row) && BigInt(row.revision!) >= BigInt(base.revision!))
        setLatest(row);
    } catch {
      /* Failed reads must not fall back to cached server fields. */
    }
  }
  const fields = taskDiff(base, {
    ...draft,
    title: draft.title === base.title ? base.title : draft.title.trim(),
    date: normalizePlanDate(draft.period, draft.date),
  });
  const dirty = !!(add.length || remove.length || Object.keys(fields).length);
  const invalid =
    !!timingError(draft, zone) ||
    !!reminderError(draft, zone) ||
    !draft.title.trim() ||
    add.some((id) => !data!.notes.some((n) => n.id === id)) ||
    (draft.period !== "none" && !normalizePlanDate(draft.period, draft.date));
  function reset(row: Task) {
    row = normalizeTask(row, zone);
    setBase(row);
    setDraft(row);
    setLatest(undefined);
    setAdd([]);
    setRemove([]);
    setError("");
    setChoice(false);
    setConfirm(false);
    setUndo([]);
  }
  async function submit(command: TaskCommand, follow = false) {
    if (busy || stale) return;
    setBusy(true);
    setError("");
    try {
      if (
        command.type === "task.patch" &&
        mode === "api" &&
        (command.archive ||
          command.restoreEvent ||
          command.fields?.startAt === "")
      ) {
        if (!(await confirmSchedule(command))) return;
      }
      if (
        command.type === "task.patch" &&
        command.fields?.period === "day" &&
        ["week", "month", "year"].includes(base.period) &&
        !(await ask({
          title: "改为日计划",
          message: "原周期目标将改为日计划，保留原任务及关联。",
          confirm: "改为日计划",
        }))
      )
        return;
      const next = await runTask(command);
      if (command.type === "task.transition") {
        onClose();
        return;
      }
      const saved = next.tasks.find((t) => t.id === base.id)!;
      if (
        saved?.eventId &&
        ((command.type === "task.complete" && command.completed) ||
          (command.type === "task.patch" &&
            (command.restoreEvent ||
              Object.keys(command.fields ?? {}).some((k) =>
                ["period", "date", "due", "startAt", "endAt"].includes(k),
              ))))
      )
        onUndo?.(saved);
      reset(saved);
      if (command.type === "task.patch" && command.remove?.length)
        setUndo(command.remove);
      if (follow) setConfirm(true);
      else if (
        command.type === "task.complete" ||
        (command.type === "task.patch" && !command.remove?.length)
      )
        onClose();
    } catch (e) {
      setError((e as Error).message + " 请保留当前输入，核对最新版本。");
      setChoice(false);
      await readConflict();
    } finally {
      setBusy(false);
    }
  }
  const save = (follow = false) =>
    submit(
      {
        type: "task.patch",
        task: base,
        fields,
        add,
        remove,
        archive: (base.period === "day" && !!draft.startAt) || undefined,
      },
      follow,
    );
  const complete = () =>
    submit({ type: "task.complete", task: base, completed: !base.done });
  const action = base.done ? "重开" : "完成";
  return (
    <Modal
      side
      title="任务详情"
      onClose={() => {
        if (busy) return;
        if (!dirty) onClose();
        else void ask(discardChanges).then((discard) => discard && onClose());
      }}
      footer={
        <>
          <button
            className="secondary"
            disabled={busy || stale || choice}
            onClick={() => (dirty ? setChoice(true) : void complete())}
          >
            {confirm ? "确认" : ""}
            {action}事项
          </button>
          <button
            className="primary"
            disabled={busy || stale || choice || invalid || !dirty}
            onClick={() => void save()}
          >
            保存事项
          </button>
        </>
      }
    >
      <ErrorMessage message={error} />
      {stale && (
        <div role="alert">
          事项或知识库已变化，草稿仍在。
          {!wrongScope && comparison && (
            <>
              最新版本 {comparison.revision} · {comparison.title} ·{" "}
              {comparison.description}
              <p>
                {displayPlanLabel(comparison.period, comparison.date)} · 开始{" "}
                {labelTime(comparison.startAt) || "无"} · 截止{" "}
                {labelTime(endOf(comparison)) || "无"} ·{" "}
                {comparison.done ? "已完成" : "未完成"} · 关联{" "}
                {taskLinks(comparison)
                  .map((e) => e.note_id)
                  .join("、")}
              </p>
              {dirty &&
                !comparison.trashedAt &&
                !comparison.cancelledAt &&
                !comparison.done && (
                  <button
                    onClick={async () => {
                      if (
                        await ask({
                          title: "重新应用字段",
                          message:
                            "核对服务器日期后，将本次编辑的字段重新应用到最新版本？仍需点击保存。",
                          confirm: "重新应用",
                        })
                      ) {
                        const next = normalizeTask(comparison, zone);
                        reset(next);
                        setDraft({ ...next, ...fields });
                      }
                    }}
                  >
                    重新应用字段
                  </button>
                )}
              <button onClick={() => reset(comparison)}>
                放弃输入并读取此版本
              </button>
            </>
          )}
        </div>
      )}
      {choice && (
        <div role="group" aria-label="处理未保存修改">
          <p>请先处理修改，再{action}事项。</p>
          <button
            disabled={busy || stale || invalid}
            onClick={() => void save(true)}
          >
            先保存并核对
          </button>
          <button disabled={busy || stale} onClick={() => void complete()}>
            放弃修改并{action}
          </button>
          <button disabled={busy} onClick={() => setChoice(false)}>
            取消
          </button>
        </div>
      )}
      {confirm && (
        <p role="status">
          已保存「{base.title}」版本 {base.revision}，请核对后确认{action}。
        </p>
      )}
      {!!undo.length && (
        <button
          disabled={busy || stale || dirty}
          onClick={() =>
            void submit({ type: "task.patch", task: base, add: undo })
          }
        >
          撤销解除 {undo.length} 项关联
        </button>
      )}
      <fieldset disabled={busy || choice} className="task-fields">
        <label>
          标题
          <input
            className="form-input"
            maxLength={512}
            value={draft.title}
            placeholder="想做的一件小事"
            onKeyDown={(e) => {
              if (
                e.key === "Enter" &&
                !e.nativeEvent.isComposing &&
                e.keyCode !== 229 &&
                dirty &&
                !invalid &&
                !stale &&
                !busy &&
                !choice
              ) {
                e.preventDefault();
                void save();
              }
            }}
            onChange={(e) => setDraft({ ...draft, title: e.target.value })}
          />
        </label>
        <div className="task-tools">
          {base.editToken && (
            <PropertiesPanel
              row={base}
              current={comparison ?? null}
              reselect={reset}
              disabled={dirty || stale || busy}
              save={async (task, fields) => {
                setBusy(true);
                try {
                  const next = await runTask({
                    type: "task.patch",
                    task,
                    fields,
                  });
                  const saved = next.tasks.find((t) => t.id === base.id);
                  if (saved) reset(saved);
                } catch (e) {
                  await readConflict();
                  throw e;
                } finally {
                  setBusy(false);
                }
              }}
            />
          )}
          {mode === "api" &&
            !stale &&
            !busy &&
            !choice &&
            (dirty ? (
              <small>保存后可问答、拆分与关联</small>
            ) : (
              <>
                <Link to={"/assistant?task=" + encodeURIComponent(base.id)}>
                  任务问答
                </Link>
                {capabilities()?.projects_enabled !== undefined && (
                  <Link to={"/projects/tasks/" + encodeURIComponent(base.id)}>
                    拆分与关联
                  </Link>
                )}
                {capabilities()?.focus_enabled && (
                  <Link to={"/tools/focus?task=" + encodeURIComponent(base.id)}>
                    开始专注
                  </Link>
                )}
              </>
            ))}
        </div>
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
        {!base.done && mode === "api" && (
          <div className="task-tools">
            <button
              className="secondary"
              disabled={
                stale || busy || dirty || dayOf(endOf(base)) === currentDay
              }
              onClick={() =>
                void submit({
                  type: "task.patch",
                  task: base,
                  fields: {
                    endAt: currentDay,
                    ...(dayOf(base.startAt) > currentDay
                      ? { startAt: "" }
                      : {}),
                  },
                })
              }
            >
              今天
            </button>
            <small>截止设为今天，保留独立安排。</small>
          </div>
        )}
        <Timing draft={draft} set={setDraft} />
        {base.done && <p>完成时间 {base.completedAt}</p>}
        <div className="field-pair">
          <label>
            计划
            <select
              className="form-input"
              aria-label="计划"
              value={draft.period}
              onChange={(e) =>
                setDraft({
                  ...draft,
                  period: e.target.value as Task["period"],
                  date: normalizePlanDate(
                    e.target.value,
                    draft.date || today(data!.preferences?.timezone),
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
        </div>
        {draft.period !== "none" && (
          <label>
            {draft.period === "day" ? "安排日期" : "选择目标所属的时间"}
            <input
              className="form-input"
              min="0001-01-01"
              max="9998-12-31"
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
        <div className="task-tools">
          {!base.done && (
            <button
              className="secondary"
              disabled={stale || dirty}
              onClick={async () => {
                const reason = await askText({
                  title: "取消事项",
                  message: "确认取消「" + base.title + "」？",
                  input: {
                    label: "取消原因（选填）",
                    optional: true,
                    maxLength: 4096,
                  },
                  confirm: "取消事项",
                  cancel: "保留事项",
                  danger: true,
                });
                if (reason !== null)
                  void submit({
                    type: "task.transition",
                    task: base,
                    action: "cancel",
                    reason,
                  });
              }}
            >
              取消事项
            </button>
          )}
          <button
            className="secondary"
            disabled={stale || dirty}
            onClick={async () => {
              if (
                await ask({
                  title: "移到回收站",
                  message: "事项会移到回收站并保留全部关联，可以在回收站恢复。",
                  confirm: "移到回收站",
                  danger: true,
                })
              )
                void submit({
                  type: "task.transition",
                  task: base,
                  action: "delete",
                });
            }}
          >
            移到回收站
          </button>
          {base.period === "none" && mode === "api" && (
            <button
              className="text-button"
              disabled={stale || dirty}
              onClick={async () => {
                try {
                  let cursor = "",
                    event;
                  do {
                    const page = await api(
                      "/tasks/" +
                        base.id +
                        "/events" +
                        (cursor ? "?cursor=" + encodeURIComponent(cursor) : ""),
                    );
                    event = page.items.find(
                      (item: any) => item.delta?.archived_day_a,
                    );
                    cursor = page.next_cursor;
                  } while (!event && cursor);
                  if (!event) {
                    setError("没有可恢复的旧安排日。");
                    return;
                  }
                  await submit({
                    type: "task.patch",
                    task: base,
                    restoreEvent: event.id,
                    fields: { startAt: "" },
                  });
                } catch (e) {
                  setError((e as Error).message);
                }
              }}
            >
              恢复原安排日
            </button>
          )}
        </div>
        {!wrongScope && (
          <TaskSources
            task={base}
            add={add}
            remove={remove}
            toggle={(id, exists) => {
              const set = exists ? setRemove : setAdd;
              set((ids) =>
                ids.includes(id) ? ids.filter((i) => i !== id) : [...ids, id],
              );
            }}
          />
        )}
        <p className="inline-note">
          {displayPlanLabel(draft.period, draft.date)} · 改期不会修改截止日期。
        </p>
      </fieldset>
    </Modal>
  );
}

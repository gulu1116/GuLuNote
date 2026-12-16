import { PropertiesPanel } from "./PropertiesPanel";
import { TaskSources } from "./TaskSources";
import {
  rememberTaskSource,
  taskDiff,
  taskLinks,
  sameScope,
  readTask,
  type TaskCommand,
} from "../data/tasks";
import { api } from "../data/server";
import { useState, useEffect } from "react";
import { useLibrary } from "../data/context";
import { type Task, today } from "../data/types";
import { normalizePlanDate, displayPlanLabel } from "../lib/domain";
import { Modal, ErrorMessage } from "./Primitives";
export function TaskDialog({
  task,
  onClose,
}: {
  task: Task;
  onClose: () => void;
}) {
  return (
    <TaskEditor
      key={JSON.stringify([
        task.scope?.library_id,
        task.scope?.library_epoch,
        task.id,
      ])}
      task={task}
      onClose={onClose}
    />
  );
}

function TaskEditor({ task, onClose }: { task: Task; onClose: () => void }) {
  const { data, runTask, mode, disconnected, accessDenied } = useLibrary();
  useEffect(() => {
    rememberTaskSource("task", task.scope, task.id);
  }, [task]);
  const [base, setBase] = useState(task),
    [draft, setDraft] = useState(task);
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
    !draft.title.trim() ||
    add.some((id) => !data!.notes.some((n) => n.id === id)) ||
    (draft.period !== "none" && !normalizePlanDate(draft.period, draft.date));
  function reset(row: Task) {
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
      const next = await runTask(command);
      const saved = next.tasks.find((t) => t.id === base.id)!;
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
    submit({ type: "task.patch", task: base, fields, add, remove }, follow);
  const complete = () =>
    submit({ type: "task.complete", task: base, completed: !base.done });
  const action = base.done ? "重开" : "完成";
  return (
    <Modal
      side
      title="任务详情"
      onClose={() => {
        if (!busy && (!dirty || window.confirm("放弃尚未保存的更改？")))
          onClose();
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
                {displayPlanLabel(comparison.period, comparison.date)} · 截止{" "}
                {comparison.due || "无"} ·{" "}
                {comparison.done ? "已完成" : "未完成"} · 关联{" "}
                {taskLinks(comparison)
                  .map((e) => e.note_id)
                  .join("、")}
              </p>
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
      <fieldset
        disabled={busy || choice}
        style={{ border: 0, minWidth: 0, padding: 0 }}
      >
        <label>
          标题
          <input
            className="form-input"
            maxLength={512}
            value={draft.title}
            placeholder="想做的一件小事"
            onChange={(e) => setDraft({ ...draft, title: e.target.value })}
          />
        </label>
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
              aria-label="计划"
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
              min="0001-01-01"
              max="9998-12-31"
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

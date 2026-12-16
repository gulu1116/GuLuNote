import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useLibrary } from "../data/context";
import { api } from "../data/server";
import {
  recentTaskSources,
  readTask,
  sameScope,
  taskKey,
  taskLinks,
} from "../data/tasks";
import type { Note, Task } from "../data/types";
import { Modal, ErrorMessage } from "./Primitives";
import { MoreTasks } from "./TaskSources";

const linked = (task: Task, id: string) =>
  taskLinks(task).some((e) => e.note_id === id);

export function NoteTasks({
  note,
  onClose,
}: {
  note: Note;
  onClose: () => void;
}) {
  const { data, mode, runTask } = useLibrary();
  const [scope] = useState(data!.taskScope);
  const [query, setQuery] = useState(""),
    [view, setView] = useState("linked");
  const [reverse, setReverse] = useState<Task[]>([]),
    [cursor, setCursor] = useState("");
  const [total, setTotal] = useState<number>();
  const [selected, setSelected] = useState<Task[]>([]),
    [undo, setUndo] = useState<Task[]>([]);
  const [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  const invalid =
    !sameScope(scope, data!.taskScope) ||
    note.libraryEpoch !== scope?.library_epoch;
  const id = note.id;
  const tasks = data!.tasks;
  const readPage = async (cursor: string) => {
    const params = new URLSearchParams({ note_id: id, limit: "100", cursor });
    const result = await api("/tasks?" + params);
    if (result.items.some((r: Task["scope"]) => !sameScope(r, scope)))
      throw Error("请重新打开当前知识库。");
    return result;
  };
  useEffect(() => {
    if (invalid || mode === "demo") return;
    let live = true;
    void readPage("")
      .then((page) => {
        if (!live) return;
        setReverse(page.items.map(readTask));
        setCursor(page.next_cursor);
        setTotal(page.total);
      })
      .catch((e) => {
        if (live) setError(e.message);
      });
    return () => {
      live = false;
    };
  }, [id, tasks, invalid, mode]);
  const rows = new Map(reverse.map((t) => [t.id, t]));
  for (const t of tasks) {
    if (BigInt(t.revision ?? 0) >= BigInt(rows.get(t.id)?.revision ?? 0))
      rows.set(t.id, t);
  }
  const recent = recentTaskSources("task", scope);
  const all = [...rows.values()];
  if (view === "recent")
    all.sort((a, b) => recent.indexOf(a.id) - recent.indexOf(b.id));
  const chosen = (task: Task) => selected.some((s) => s.id === task.id);
  const shown = all.filter(
    (t) =>
      (view === "recent"
        ? recent.includes(t.id)
        : view === "linked"
          ? linked(t, id)
          : view === "done"
            ? t.done
            : view === "open"
              ? !t.done
              : view === "selected"
                ? chosen(t)
                : true) &&
      t.title.toLowerCase().includes(query.trim().toLowerCase()),
  );
  const removed = selected.filter((t) => linked(t, id));
  const unavailable = selected.filter(
    (t) =>
      invalid ||
      (mode === "api" && !t.editToken) ||
      rows.get(t.id)?.editToken !== t.editToken,
  );
  async function apply(list: Task[], restoring = false) {
    setBusy(true);
    setError("");
    try {
      for (const task of list) {
        const remove = linked(task, id);
        const next = await runTask({
          type: "task.patch",
          task,
          ...(remove ? { remove: [id] } : { add: [id] }),
        });
        const saved = next.tasks.find((t) => t.id === task.id)!;
        if (remove)
          setUndo((items) => [...items.filter((t) => t.id !== task.id), saved]);
        else setUndo((items) => items.filter((t) => t.id !== task.id));
        setSelected((items) => items.filter((t) => t.id !== task.id));
      }
    } catch (e) {
      setError(
        (e as Error).message +
          (restoring ? " 请重读后核对撤销结果。" : " 已停止，未确认项仍保留。"),
      );
    } finally {
      setBusy(false);
    }
  }
  return (
    <Modal
      side
      title="关联事项"
      onClose={() => {
        if (!busy) onClose();
      }}
      confirmDiscard
    >
      <ErrorMessage message={error} />
      {invalid ? (
        <p role="alert">知识库已变化，请重新打开笔记。</p>
      ) : (
        <>
          <p>
            {note.title} · 已关联{" "}
            {mode === "demo"
              ? all.filter((t) => linked(t, id)).length
              : (data!.taskCounts?.[id] ?? total ?? "…")}
          </p>
          <input
            className="form-input"
            aria-label="搜索事项"
            placeholder="搜索已加载事项"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
          <select
            className="form-input"
            aria-label="事项状态"
            value={view}
            onChange={(e) => setView(e.target.value)}
          >
            <option value="linked">已关联</option>
            <option value="all">全部（最近更新优先）</option>
            <option value="recent">本页最近打开</option>
            <option value="open">未完成</option>
            <option value="done">已完成</option>
            <option value="selected">已选</option>
          </select>
          {shown.map((task) => (
            <div className="file-row" key={taskKey(task)}>
              <label>
                <input
                  disabled={busy}
                  type="checkbox"
                  checked={chosen(task)}
                  onChange={() =>
                    setSelected(
                      chosen(task)
                        ? selected.filter((t) => t.id !== task.id)
                        : [...selected, task],
                    )
                  }
                />
                {task.title} ·{" "}
                {linked(task, id) ? "已关联，选中解除" : "可关联"}
              </label>
              <Link to={"/planner?task=" + task.id}>详情</Link>
            </div>
          ))}
          {view === "linked" ? (
            cursor && (
              <button
                disabled={busy}
                onClick={async () => {
                  setBusy(true);
                  try {
                    const page = await readPage(cursor);
                    setReverse([...reverse, ...page.items.map(readTask)]);
                    setCursor(page.next_cursor);
                  } catch (e) {
                    setError((e as Error).message);
                  } finally {
                    setBusy(false);
                  }
                }}
              >
                加载更多关联
              </button>
            )
          ) : (
            <MoreTasks />
          )}
          <p>
            逐项提交 · 新增 {selected.length - removed.length} · 重复项已合并 ·
            解除 {removed.length} · 不可用 {unavailable.length}
          </p>
          {selected.map((t) => (
            <button
              key={t.id}
              disabled={busy}
              className="text-button"
              onClick={() => setSelected(selected.filter((s) => s.id !== t.id))}
            >
              {linked(t, id) ? "解除" : "新增"}「{t.title}」 ×
            </button>
          ))}
          <div className="action-row">
            <button
              className="primary"
              disabled={busy || !selected.length || !!unavailable.length}
              onClick={() => void apply(selected)}
            >
              确认关联变更
            </button>
            {!!undo.length && (
              <button
                disabled={busy || !!selected.length}
                onClick={() => void apply(undo, true)}
              >
                撤销解除 {undo.length} 项
              </button>
            )}
          </div>
        </>
      )}
    </Modal>
  );
}

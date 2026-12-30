import { useLazyRef } from "../hooks/latest";
import { useLayoutEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useLibrary } from "../data/context";
import { api, libraryScope } from "../data/session";
import {
  checkRemoval,
  linkedToNote as linked,
  matchesRemoval,
  pendingRemovals,
  type PendingRemoval,
  noteTaskRows,
  noteTaskVersion,
  pendingLinkUndo,
  selectionChanged,
  readTask,
  reverseTaskQuery,
  taskKey,
  taskSelectionBatch,
} from "../data/tasks";
import { recentTaskSources } from "../data/opened";
import { sameScope } from "../data/operations";
import type { LibraryData, Note, Task } from "../data/types";
import { Modal, ErrorMessage } from "./Primitives";
import { MoreTasks } from "./TaskSources";
import { taskUndoFeedback } from "./taskUndoFeedback";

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
  const [page, setPage] = useState<{
    tasks: Task[];
    details: Task[];
    items: Task[];
    count: number;
    cursor: string;
  }>();
  const [selected, setSelected] = useState<Task[]>([]),
    [undo, setUndo] = useState<Task[]>([]);
  const revisions = useLazyRef(() => new Map<string, bigint>());
  const [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  const invalid =
    !sameScope(scope, data!.taskScope) ||
    note.libraryEpoch !== scope?.library_epoch;
  const id = note.id;
  const tasks = data!.tasks;
  const active = useRef<ReturnType<typeof reverseTaskQuery> | null>(null);
  const [details, setDetails] = useState<Task[]>([]);
  // 只记录明确冲突的原版本。换代待取、失败或缺页都不能撤销这个事实。
  const [known, setKnown] = useState(new Set<string>());
  const accepted = useRef<ReturnType<typeof noteTaskRows> | null>(null);
  const [result, setResult] = useState<
    | { succeeded: number; remaining: Task[] }
    | { succeeded: number; checked: boolean }
  >();
  const [receiptNotice, setReceiptNotice] = useState("");
  // 服务明确拒绝的项已移出撤销列表，只保留 ID 用于提示。
  const [undoRejected, setUndoRejected] = useState<string[]>([]);
  const [loadingMore, setLoadingMore] = useState(false);
  useLayoutEffect(() => {
    setPage(undefined);
    setLoadingMore(false);
    if (invalid || mode === "demo") return;
    const request = reverseTaskQuery(
      api,
      id,
      scope,
      (items, count, next) => {
        // 同一次批量操作中，反查回包也可能早于下一次渲染。
        const snapshot = noteTaskRows(
          id,
          items,
          tasks,
          !next && count === items.length,
          details,
        );
        accepted.current = snapshot;
        setKnown((old) => {
          const versions = new Set(old);
          for (const task of items)
            if (task.editToken && linked(task, id))
              versions.delete(noteTaskVersion(id, task));
          for (const key of snapshot.conflicts)
            versions.add(noteTaskVersion(id, snapshot.rows.get(key)!));
          return versions;
        });
        setPage({ tasks, details, items, count, cursor: next });
      },
      setError,
    );
    active.current = request;
    void request.load();
    return () => {
      request.close();
      accepted.current = null;
      active.current = null;
    };
  }, [id, tasks, invalid, mode, scope, details]);
  const currentPage =
    page?.tasks === tasks && page.details === details ? page : undefined;
  const reverse = currentPage?.items ?? [];
  const cursor = currentPage?.cursor;
  const total = currentPage?.count;
  const { rows, members, conflicts, available } = noteTaskRows(
    id,
    reverse,
    tasks,
    !cursor && total === reverse.length,
    details,
    known,
  );
  function usable(task: Task) {
    return (
      !invalid &&
      (mode === "demo" || (sameScope(task.scope, scope) && available(task)))
    );
  }
  // 已判冲突的选择不能在下一轮首、续页待取时重新生效。
  const [rejected, setRejected] = useState<Task[]>([]);
  // 一项只允许勾选一次。保留原对象供提交前核对，null 表示仍勾选但已失效。
  const blocked = new Set(rejected);
  const chosen = new Map<string, Task | null>();
  let removed = 0, unavailable = 0;
  for (const task of selected) {
    const valid = usable(task) && !blocked.has(task);
    chosen.set(task.id, valid ? task : null);
    if (!valid) unavailable++;
    else if (linked(task, id)) removed++;
  }
  // 续页或另一项提交可能在确认期间改变候选。每次写入前再核对原选择。
  const canSubmit = useRef<(task: Task, restoring: boolean) => boolean>(
    () => false,
  );
  useLayoutEffect(() => {
    const stale = selected.filter((task) => {
      const current = rows.get(task.id);
      return (
        blocked.has(task) ||
        conflicts.has(task.id) ||
        (current &&
          BigInt(current.revision ?? 0) >= BigInt(task.revision ?? 0) &&
          chosen.get(task.id) === null)
      );
    });
    if (
      stale.length !== rejected.length ||
      stale.some((task, i) => task !== rejected[i])
    )
      setRejected(stale);
    canSubmit.current = (task, restoring) =>
      restoring
        ? !selected.length && undo.includes(task) && usable(task)
        : chosen.get(task.id) === task;
    return () => {
      canSubmit.current = () => false;
    };
  });
  async function refresh(task: Task) {
    const request = active.current;
    if (busy || !request) return;
    setBusy(true);
    setError("");
    try {
      const row = readTask(await api("/tasks/" + task.id));
      if (active.current !== request) return;
      if (
        row.id !== task.id ||
        !sameScope(row.scope, scope) ||
        !row.editToken ||
        BigInt(row.revision!) < BigInt(task.revision ?? 0)
      )
        throw Error("无法核对当前事项，请重新打开。");
      setDetails((items) => [...items.filter((t) => t.id !== row.id), row]);
    } catch (e) {
      if (active.current === request) setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  const recent = recentTaskSources("task", scope);
  const all =
    mode === "api" && view === "linked" ? members : [...rows.values()];
  if (view === "recent")
    all.sort((a, b) => recent.indexOf(a.id) - recent.indexOf(b.id));
  const term = query.trim().toLowerCase();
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
                ? chosen.has(t.id)
                : true) &&
      t.title.toLowerCase().includes(term),
  );
  const pendingUndo = (task: Task) =>
    mode === "api" && !invalid && pendingLinkUndo(task, id);
  // 其它过期项不能挡住未决项查号，也不能跟着这次核对一起发出。
  const waiting = undo.filter(pendingUndo);
  const pending = waiting[0];
  const undoList = pending ? [pending] : undo;
  const blockedUndo = !pending && !undo.every(usable);
  const feedback = taskUndoFeedback(
    undo,
    waiting,
    usable,
    undoRejected.length,
    result && "checked" in result ? result : undefined,
  );
  const removals = mode === "api" && !invalid ? pendingRemovals(scope, id) : [];
  async function checkOriginal(item: PendingRemoval) {
    if (busy || !scope || !removals.includes(item)) return;
    setBusy(true);
    setError("");
    setReceiptNotice("");
    try {
      const confirmed = await checkRemoval(
        item,
        (path) => api(path, {}, false),
        () =>
          !!active.current &&
          libraryScope() === scope.library_id + "." + scope.library_epoch,
      );
      if (!confirmed) {
        setError("尚未查到原解除回执，请稍后再核对。未重新提交。");
        return;
      }
      // 只结算原选择，不合并历史行、不追加撤销，也不继续处理其它项。
      const keep = (task: Task) => !matchesRemoval(item, task);
      setKnown((old) => new Set(old).add(noteTaskVersion(id, item.task)));
      setSelected((items) => items.filter(keep));
      if (
        result &&
        "remaining" in result &&
        result.remaining.some((t) => !keep(t))
      ) {
        setResult({
          succeeded: result.succeeded + 1,
          remaining: result.remaining.filter(keep),
        });
      }
      setReceiptNotice("已按原号核实解除成功 1 项。");
    } catch (e) {
      const status = (e as { status?: number }).status;
      setError(
        status === 403 || status === 404
          ? "当前无法读取原解除结果，请核对事项和访问权限。"
          : "原解除回执核对失败，请稍后再核对。未重新提交。",
      );
    } finally {
      setBusy(false);
    }
  }
  async function apply(list: Task[], restoring = false) {
    if (
      busy ||
      !list.every(
        (task) =>
          canSubmit.current(task, restoring) ||
          (restoring && pendingUndo(task)),
      )
    )
      return;
    setBusy(true);
    setError("");
    let succeeded = 0;
    let previous: LibraryData | undefined;
    const batch = taskSelectionBatch(
      restoring ? list : [...undo, ...list],
      revisions.current,
      restoring,
    );
    setReceiptNotice("");
    setResult(undefined);
    try {
      for (const task of list) {
        const verifySelection = (latest?: LibraryData, stale = false) => {
          const read = accepted.current;
          const changed =
            stale ||
            (mode === "api" && latest && selectionChanged(id, task, latest));
          if (changed)
            setKnown((old) => new Set(old).add(noteTaskVersion(id, task)));
          if (
            changed ||
            !canSubmit.current(task, restoring) ||
            (read && read.rows.has(task.id) && !read.available(task))
          )
            throw Error("关联状态已变化，请刷新事项并重新选择。");
        };
        // 待确认的撤销先按原载荷查号。若仍需发出，队列内的 verifySelection 仍会执行。
        if (!restoring || !pendingUndo(task)) verifySelection(previous);
        const remove = !restoring && linked(task, id);
        const next = await runTask({
          type: "task.patch",
          task,
          batch,
          verifySelection,
          ...(remove ? { remove: [id] } : { add: [id] }),
        });
        previous = next;
        succeeded++;
        const saved =
          batch.confirmed ?? next.tasks.find((t) => t.id === task.id)!;
        if (undoRejected.includes(task.id))
          setUndoRejected((ids) => ids.filter((id) => id !== task.id));
        if (remove)
          setUndo((items) => [...items.filter((t) => t.id !== task.id), saved]);
        else setUndo((items) => items.filter((t) => t.id !== task.id));
        setSelected((items) => items.filter((t) => t.id !== task.id));
      }
    } catch (e) {
      const failure = e as { status?: number; code?: string };
      if (
        restoring &&
        failure.status === 409 &&
        failure.code === "REVISION_CONFLICT"
      ) {
        const task = list[succeeded];
        setKnown((old) => new Set(old).add(noteTaskVersion(id, task)));
        setUndo((items) => items.filter((item) => item !== task));
        setUndoRejected((ids) => [...ids, task.id]);
        setError("事项已变化，请刷新事项并重新选择。");
      } else
        setError(
          (e as Error).message + (restoring ? "" : " 已停止，未确认项仍保留。"),
        );
    } finally {
      setResult(
        restoring
          ? { succeeded, checked: !!pending }
          : { succeeded, remaining: list.slice(succeeded) },
      );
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
      {result && "remaining" in result && (
        <p role="status">
          已成功 {result.succeeded} 项，剩余 {result.remaining.length} 项。
        </p>
      )}
      {invalid ? (
        <p role="alert">知识库已变化，请重新打开笔记。</p>
      ) : (
        <>
          {receiptNotice && <p role="status">{receiptNotice}</p>}
          {removals.length > 0 && (
            <p>核对只查原号，不会重新提交。整页重载后将无法在此查号。</p>
          )}
          {removals.map((item) => (
            <div className="file-row" key={item.operationId}>
              <span>原解除待核对 · 操作号 {item.operationId.slice(0, 8)}</span>
              <button disabled={busy} onClick={() => void checkOriginal(item)}>
                核对解除回执
              </button>
            </div>
          ))}
          <p>
            {note.title} · 已关联{" "}
            {mode === "demo"
              ? all.filter((t) => linked(t, id)).length
              : (total ?? "…")}
          </p>
          <input
            className="form-input"
            data-transient
            aria-label="搜索事项"
            placeholder="搜索已加载事项"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
          <select
            className="form-input"
            data-transient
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
                  disabled={busy || (!chosen.has(task.id) && !usable(task))}
                  type="checkbox"
                  checked={chosen.has(task.id)}
                  onChange={() =>
                    setSelected(
                      chosen.has(task.id)
                        ? selected.filter((t) => t.id !== task.id)
                        : [...selected, task],
                    )
                  }
                />
                {task.title} ·{" "}
                {conflicts.has(task.id)
                  ? "关联状态冲突，请刷新事项"
                  : !usable(task)
                    ? "不可用"
                    : linked(task, id)
                      ? "已关联，选中解除"
                      : "可关联"}
              </label>
              {(conflicts.has(task.id) ||
                chosen.get(task.id) === null) && (
                <button disabled={busy} onClick={() => refresh(task)}>
                  刷新事项
                </button>
              )}
              <Link to={"/planner?task=" + task.id}>详情</Link>
            </div>
          ))}
          {view === "linked" ? (
            cursor && (
              <button
                disabled={busy || loadingMore}
                onClick={async () => {
                  const request = active.current;
                  if (!request) return;
                  setLoadingMore(true);
                  await request.load();
                  if (active.current === request) setLoadingMore(false);
                }}
              >
                加载更多关联
              </button>
            )
          ) : (
            <MoreTasks />
          )}
          <p>
            逐项提交 · 新增 {selected.length - unavailable - removed} · 重复项已合并 ·
            解除 {removed} · 不可用 {unavailable}
          </p>
          {!!unavailable && (
            <p role="alert">
              旧选择不可用，请核对当前状态，取消旧选择后重新选择。
            </p>
          )}
          {selected.map((t) => (
            <button
              key={t.id}
              disabled={busy}
              className="text-button"
              onClick={() => setSelected(selected.filter((s) => s.id !== t.id))}
            >
              {!chosen.get(t.id) ? "不可用" : linked(t, id) ? "解除" : "新增"}
              「{t.title}」 ×
            </button>
          ))}
          {!busy && feedback.status && (
            <p role={blockedUndo ? "alert" : "status"}>{feedback.status}</p>
          )}
          <div className="action-row">
            <button
              className="primary"
              disabled={busy || !selected.length || !!unavailable}
              onClick={() => void apply(selected)}
            >
              确认关联变更
            </button>
            {!!undo.length && (
              <button
                disabled={busy || !!selected.length || blockedUndo}
                onClick={() => void apply(undoList, true)}
              >
                {feedback.button}
              </button>
            )}
          </div>
        </>
      )}
    </Modal>
  );
}

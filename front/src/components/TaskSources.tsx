import { findNote } from "../lib/domain";
import { entryOption } from "./options";
import { idSet } from "../lib/group-by";
import { observeResult } from "../lib/observe";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useLibrary } from "../data/context";
import { api } from "../data/session";
import { taskLinks } from "../data/tasks";
import { recentTaskSources } from "../data/opened";
import { sameScope } from "../data/operations";
import { sectionNames, type Note, type Task, type NoteLink } from "../data/types";

function Source({ edge, task }: { edge: NoteLink; task: Task }) {
  const { data, mode } = useLibrary();
  const note = findNote(data!.notes, edge.note_id);
  const [title, setTitle] = useState("");
  const current = sameScope(data!.taskScope, task.scope);
  useEffect(() => {
    if (!current || note || edge.is_broken || mode === "demo") return;
    return observeResult(
      api("/notes/" + edge.note_id),
      (row) => {
        if (sameScope(row, task.scope)) setTitle(row.title);
      },
      () => {},
    );
  }, [current, note, edge, mode, task]);
  if (!current) return <span>原知识库 · {edge.note_id}</span>;
  if (edge.is_broken)
    return (
      <span>
        {edge.reason === "trashed"
          ? "已回收"
          : edge.reason === "deleted"
            ? "已删除"
            : "历史缺失"}{" "}
        · {edge.note_id}
      </span>
    );
  return (
    <Link to={"/notes/" + edge.note_id}>
      {note?.title || title || edge.note_id}
      {(edge.archived || note?.archivedAt) && "（已归档）"}
    </Link>
  );
}

export function FirstSource({ task }: { task: Task }) {
  const links = taskLinks(task);
  return links.length ? (
    <small>
      <Source edge={links[0]} task={task} />
      {links.length > 1 && " +" + (links.length - 1)}
    </small>
  ) : null;
}

export function MoreTasks() {
  const { data, run, reload } = useLibrary();
  const [error, setError] = useState(false),
    [busy, setBusy] = useState(false);
  const cursor = data!.taskCursor;
  const refresh = error || data!.taskPageChanged;
  if (!cursor) return null;
  return (
    <p className="inline-note">
      当前仅显示已加载事项（{data!.tasks.length} /{" "}
      {refresh ? "…" : (data!.taskTotal ?? "…")}）
      <button
        className="text-button"
        disabled={busy}
        onClick={async () => {
          setBusy(true);
          try {
            if (refresh) await reload();
            else await run({ type: "task.page", cursor });
            setError(false);
          } catch {
            setError(true);
          } finally {
            setBusy(false);
          }
        }}
      >
        {refresh ? "列表已变化或连接中断，刷新" : "加载更多事项"}
      </button>
    </p>
  );
}

export function noteAdditions(notes: Note[], add: string[]) {
  const ids = new Set(add);
  const selected = ids.size ? notes.filter((n) => ids.has(n.id)) : [];
  const found = idSet(selected);
  return { ids, selected, missing: add.filter((id) => !found.has(id)) };
}

export function TaskSources({
  task,
  add: { ids, selected, missing },
  remove,
  toggle,
}: {
  task: Task;
  add: ReturnType<typeof noteAdditions>;
  remove: string[];
  toggle: (id: string, existing: boolean) => void;
}) {
  const { data } = useLibrary();
  const [query, setQuery] = useState(""),
    [section, setSection] = useState(""),
    [status, setStatus] = useState("");
  const links = taskLinks(task);
  const notes = data!.notes;
  const linked = new Set(links.map((edge) => edge.note_id));
  const dropped = new Set(remove);
  const term = query.trim().toLowerCase();
  const recent = recentTaskSources("note", task.scope);
  const matches = notes
    .filter(
      (n) =>
        (!section || n.section === section) &&
        n.title.toLowerCase().includes(term) &&
        (!status ||
          (status === "recent"
            ? recent.includes(n.id)
            : status === "added"
              ? ids.has(n.id)
              : status === "archived"
                ? n.archivedAt
                : !n.archivedAt)),
    )
    .sort((a, b) =>
      status === "recent"
        ? recent.indexOf(a.id) - recent.indexOf(b.id)
        : b.updatedAt.localeCompare(a.updatedAt),
    );
  return (
    <fieldset>
      <legend>关联笔记 · {links.length}</legend>
      {links.map((edge) => (
        <div className="file-row" key={edge.note_id}>
          <Source task={task} edge={edge} />
          <button
            className="text-button"
            aria-pressed={dropped.has(edge.note_id)}
            onClick={() => toggle(edge.note_id, true)}
          >
            {dropped.has(edge.note_id) ? "将解除 · 撤回" : "解除"}
          </button>
        </div>
      ))}
      <details>
        <summary>选择笔记（最近更新优先）</summary>
        <input
          className="form-input"
          aria-label="查找笔记"
          placeholder="搜索标题"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
        <div className="field-pair">
          <select
            className="form-input"
            aria-label="分区"
            value={section}
            onChange={(e) => setSection(e.target.value)}
          >
            <option value="">全部分区</option>
            {Object.entries(sectionNames).map(entryOption)}
          </select>
          <select
            className="form-input"
            aria-label="笔记状态"
            value={status}
            onChange={(e) => setStatus(e.target.value)}
          >
            <option value="">全部状态</option>
            <option value="recent">本页最近打开</option>
            <option value="active">未归档</option>
            <option value="archived">已归档</option>
            <option value="added">已选新增</option>
          </select>
        </div>
        {matches.map((n) => {
          const exists = linked.has(n.id);
          return (
            <label key={n.id}>
              <input
                type="checkbox"
                checked={exists || ids.has(n.id)}
                disabled={exists}
                onChange={() => toggle(n.id, false)}
              />
              {n.title} · {sectionNames[n.section]} {n.archivedAt && "已归档"}{" "}
              {exists && "已关联（重复）"}
            </label>
          );
        })}
      </details>
      <p className="inline-note">
        新增 {selected.length} {selected.map((n) => n.title).join("、")} ·
        已关联不重复添加 · 解除 {remove.length} · 不可用{" "}
        {ids.size - selected.length}
      </p>
      {missing.map((id) => (
        <button key={id} onClick={() => toggle(id, false)}>
          移出不可用项 {id}
        </button>
      ))}
    </fieldset>
  );
}

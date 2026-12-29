import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { CardIcon, Icon } from "../components/Primitives";
import { useLibrary } from "../data/context";
import { persist, proof } from "../data/edit-session";
import { savePendingEditor } from "../data/pending-editor";
import { api, libraryScope, write } from "../data/session";
import { draftGet } from "../data/drafts";
import { flush } from "../data/outbox";
import { type Note, uid } from "../data/types";
import {
  expected,
  toggleLine,
  type Check,
  flags,
  message,
  updated,
  type Source,
  type Capture,
} from "./client";
import { Convert } from "./Conversion";
import { CaptureEntry } from "./Timeline";

export type Line = Check & {
  line_id: string;
  block_id: string;
  heading: string;
  line_hash: string;
};
export type Group = {
  source_type: "note" | "capture";
  source_id: string;
  origin: Source;
  title: string;
  path: string;
  total: number;
  pending: number;
  items: Line[];
};
type Editor = {
  note: Note;
  body: string;
  saveBody: (original: string, next: string) => Promise<void>;
};

async function toggle(group: Group, line: Line, editor?: Editor) {
  const { source_id: id, origin: row } = group;
  const next = toggleLine(row.markdown, line);
  if (group.source_type === "capture") {
    await write(
      "/captures/" + id,
      { ...expected(row), markdown: next },
      "PATCH",
    );
  } else if (editor) {
    if (editor.body !== row.markdown) {
      await savePendingEditor(id);
      throw Error("正文已有修改，请核对保存后的原行");
    }
    await editor.saveBody(row.markdown, next);
  } else {
    await savePendingEditor(id);
    const origin = proof(row);
    if (!origin || (await draftGet(id, origin.library_epoch)))
      throw Error("存在未确认草稿，请打开正文核对");
    const writer = uid(),
      epoch = origin.library_epoch;
    await persist(
      {
        writer,
        noteId: id,
        epoch,
        seq: 0,
        key: [epoch, writer, id].join(":"),
        origin,
        original: { title: group.title, body: row.markdown },
      },
      { title: group.title, body: next },
      false,
    );
    await flush();
    if (await draftGet(id, epoch))
      throw Error("勾选尚未确认，已保留草稿，请核对原文");
  }
  updated();
}

function TodoGroup({
  group,
  editor,
  compact = false,
}: {
  group: Group;
  editor?: Editor;
  compact?: boolean;
}) {
  const { reload } = useLibrary();
  const [issue, setIssue] = useState("");
  const [working, setWorking] = useState(false);
  const [pending, setPending] = useState<Line>();
  useEffect(() => setPending(undefined), [group.origin.revision]);
  const link =
    group.source_type === "note"
      ? "/notes/" + group.source_id
      : "/captures?day=" +
        (group.origin as Capture).day_key +
        "#entry-" +
        group.source_id;
  async function change(line: Line) {
    setWorking(true);
    setPending(line);
    try {
      await toggle(group, line, editor);
      setIssue("");
      if (!editor && group.source_type === "note") await reload();
    } catch (e) {
      setIssue(message(e));
      setPending(undefined);
      updated();
    } finally {
      setWorking(false);
    }
  }
  const lines = (
    <>
      {group.items.map((line) => {
        const promoted = group.origin.targets.find(
          (t) => t.target_type === "task" && t.line_id === line.line_id,
        );
        return (
          <div
            className="capture-check"
            key={line.line_id}
            id={"line-" + line.line_id}
            tabIndex={-1}
          >
            <input
              type="checkbox"
              aria-label={line.excerpt}
              disabled={working || !!promoted}
              checked={
                pending?.line_id === line.line_id
                  ? !pending.checked
                  : line.checked
              }
              onChange={() => void change(line)}
            />
            <span>
              {!compact && line.heading && <small>{line.heading} / </small>}
              <Link
                title={compact ? group.title + " · " + line.excerpt : undefined}
                to={
                  link +
                  (group.source_type === "note" ? "?line=" + line.line_id : "")
                }
              >
                {line.excerpt || "空白待办"}
              </Link>
            </span>
            {!compact && (
              <Convert
                origin={group.origin}
                kind={group.source_type}
                line={line}
              />
            )}
          </div>
        );
      })}
      {issue && (
        <p role="alert">
          {issue} <Link to={link}>打开原文</Link>
        </p>
      )}
    </>
  );
  if (compact) return lines;
  return (
    <details open className="capture-todos">
      <summary>
        {group.title} · {group.pending} / {group.total} 未完成
      </summary>
      <small>{group.path}</small>
      {lines}
    </details>
  );
}

// 工作台初次只展示未完成项。刷新仍用服务端的新修订，但保留眼前已勾选的行供撤销。
export function firstPending(groups: Group[], visible: Group[] = []) {
  const keep = new Set(
    visible.flatMap((g) => g.items.map((line) => line.line_id)),
  );
  const result: Group[] = [];
  let left = 3;
  for (const group of groups) {
    const items = group.items
      .filter((line) => !line.checked || keep.has(line.line_id))
      .slice(0, left);
    if (!items.length) continue;
    result.push({ ...group, items });
    left -= items.length;
    if (!left) break;
  }
  return result;
}

// 勾完一篇的最后一行时，服务端会把整篇排到末尾。当前视图保持原位置。
export function keepGroupOrder(groups: Group[], previous: Group[] = []) {
  if (!previous.length) return groups;
  const rank = new Map(previous.map((g, i) => [g.source_id, i]));
  return [...groups].sort(
    (a, b) =>
      (rank.get(a.source_id) ?? previous.length) -
      (rank.get(b.source_id) ?? previous.length),
  );
}

function useRefresh() {
  const [revision, bump] = useState(0);
  useEffect(() => {
    const refresh = () => bump((v) => v + 1);
    window.addEventListener("gulunote:captures", refresh);
    return () => window.removeEventListener("gulunote:captures", refresh);
  }, []);
  return revision;
}

export function InlineTodos({ compact = false }: { compact?: boolean }) {
  const key = "inline." + libraryScope();
  const [step, setStep] = useState(Number(localStorage.getItem(key)) || 10);
  const [size, setSize] = useState(step);
  const [exclude, setExclude] = useState(
    localStorage.getItem(key + ".exclude") || "",
  );
  const [list, setList] = useState<{
    items: Group[];
    total: number;
    pending: number;
  }>();
  const [error, setError] = useState("");
  const revision = useRefresh();
  const active = flags().inline_todos_enabled;
  useEffect(() => {
    if (!active) return;
    let valid = true;
    const params = new URLSearchParams();
    for (const p of exclude.split("\n"))
      if (p.trim())
        params.append("exclude", p.trim().replace(/^\/+|\/+$/g, ""));
    api("/inline-todos?" + params)
      .then((result) => {
        if (valid) {
          setList((previous) => {
            const groups = keepGroupOrder(result.items, previous?.items);
            return {
              ...result,
              items: compact ? firstPending(groups, previous?.items) : groups,
            };
          });
          setError("");
        }
      })
      .catch((e) => {
        if (valid) setError(message(e));
      });
    return () => {
      valid = false;
    };
  }, [revision, exclude, active, compact]);
  if (!active) return null;
  return (
    <section
      className={"capture-panel glass" + (compact ? " home-inline" : "")}
    >
      <div className="capture-bar">
        <strong>
          {compact && <CardIcon name="tasks" tone="teal" />}
          文内待办
        </strong>
        {compact ? (
          <>
            {list && <small title="未完成">{list.pending}</small>}
            <Link
              to="/planner?view=inline"
              aria-label="查看全部文内待办"
              title="查看全部文内待办"
            >
              <Icon name="arrow" />
            </Link>
          </>
        ) : (
          list && (
            <span>
              {list.pending} 未完成 · 共 {list.total} 项
            </span>
          )
        )}
        {!compact && (
          <details>
            <summary>汇总设置</summary>
            <label>
              初显篇数
              <input
                type="number"
                min="1"
                max="100"
                value={step}
                onChange={(e) => {
                  const value = Math.min(
                    100,
                    Math.max(1, Number(e.target.value)),
                  );
                  setStep(value);
                  setSize(value);
                  localStorage.setItem(key, String(value));
                }}
              />
            </label>
            <label>
              排除目录及后代（每行一个完整路径，自动排除工具区）
              <textarea
                defaultValue={exclude}
                onBlur={(e) => {
                  setExclude(e.target.value);
                  localStorage.setItem(key + ".exclude", e.target.value);
                }}
              />
            </label>
          </details>
        )}
      </div>
      {error && (
        <p role="alert">
          {error} <button onClick={updated}>重试</button>
        </p>
      )}
      {list && !error && compact && (
        <div className="capture-mini">
          {list.items.map((g) => (
            <TodoGroup key={g.source_id} group={g} compact />
          ))}
          {!list.items.length && <p>没有未完成的文内待办</p>}
        </div>
      )}
      {!compact &&
        list?.items
          .slice(0, size)
          .map((g) => <TodoGroup key={g.source_id} group={g} />)}
      {!compact && list && list.items.length > size && (
        <button className="text-button" onClick={() => setSize(size + step)}>
          继续展开 · 剩余 {list.items.length - size} 篇
        </button>
      )}
    </section>
  );
}

export function EditorActions(editor: Editor) {
  const { note, body } = editor;
  const [params] = useSearchParams();
  const [items, setItems] = useState<Capture[]>([]);
  const [group, setGroup] = useState<Group>();
  const [error, setError] = useState("");
  const revision = useRefresh();
  const active = flags().inline_todos_enabled;
  const day = note.body.includes("#day-") || note.body.includes("#capture-");
  useEffect(() => {
    let valid = true;
    setError("");
    if (day)
      api("/day-records/by-note/" + note.id)
        .then((d) => {
          if (valid) setItems(d.items);
        })
        .catch((e) => {
          if (valid) setError(message(e));
        });
    else setItems([]);
    if (active && !note.archivedAt)
      api("/inline-todos?source_type=note&source_id=" + note.id)
        .then((d) => {
          if (valid) setGroup(d.items[0]);
        })
        .catch((e) => {
          if (valid) setError(message(e));
        });
    else setGroup(undefined);
    return () => {
      valid = false;
    };
  }, [note.id, note.revision, day, revision, active]);
  useEffect(() => {
    const target = params.get("capture")
      ? "entry-" + params.get("capture")
      : "line-" + params.get("line");
    const node = document.getElementById(target);
    if (node) {
      const panel = node.closest<HTMLElement>(".capture-editor");
      if (panel)
        panel.scrollTop +=
          node.getBoundingClientRect().top -
          panel.getBoundingClientRect().top -
          panel.clientHeight / 3;
      node.focus({ preventScroll: true });
    }
  }, [params, items, group]);
  if (!items.length && !group?.items.length && !error) return null;
  return (
    <section className="capture-editor">
      {error && <p role="alert">{error}</p>}
      {items.map((row) => (
        <CaptureEntry row={row} key={row.id} diary />
      ))}
      {group && !!group.items.length && active && (
        <TodoGroup group={group} editor={{ ...editor, body }} />
      )}
    </section>
  );
}

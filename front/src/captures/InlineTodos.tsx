import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useLibrary } from "../data/context";
import { persist, proof } from "../data/edit-session";
import { savePendingEditor } from "../data/pending-editor";
import { api, draftGet, flush, libraryScope, write } from "../data/server";
import { type Note, uid } from "../data/types";
import {
  expected,
  flags,
  message,
  updated,
  type Source,
  type Capture,
} from "./client";
import { Convert } from "./Conversion";
import { CaptureEntry } from "./Timeline";

export type Line = {
  position: number;
  line_id: string;
  block_id: string;
  heading: string;
  line_hash: string;
  checked: boolean;
  excerpt: string;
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

export function toggleLine(body: string, item: Line) {
  const lines = body.split(/(\r\n|\n|\r)/);
  const i = item.position * 2;
  const match = lines[i]?.match(
    /^((?:[ \t]*>[ \t]*)*[ \t]*(?:(?:[-*+]|\d+[.)])[ \t]+)?)\[([ xX])\](?:[ \t]+|$)(.*)$/,
  );
  if (
    !match ||
    match[3] !== item.excerpt ||
    (match[2] !== " ") !== item.checked
  )
    throw Error("原行已变化，请打开正文核对");
  const pos = match[1].length + 1;
  lines[i] =
    lines[i].slice(0, pos) +
    (item.checked ? " " : "x") +
    lines[i].slice(pos + 1);
  return lines.join("");
}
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

export function TodoGroup({
  group,
  editor,
}: {
  group: Group;
  editor?: Editor;
}) {
  const { reload } = useLibrary();
  const [issue, setIssue] = useState("");
  const [working, setWorking] = useState(false);
  const [pending, setPending] = useState<Line>();
  useEffect(() => setPending(undefined), [group.origin.revision]);
  const link =
    group.source_type === "note"
      ? "/notes/" + group.source_id
      : "/captures#entry-" + group.source_id;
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
  return (
    <details open className="capture-todos">
      <summary>
        {group.title} · {group.pending} / {group.total} 未完成
      </summary>
      <small>{group.path}</small>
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
              {line.heading && <small>{line.heading} / </small>}
              <Link
                to={
                  link +
                  (group.source_type === "note" ? "?line=" + line.line_id : "")
                }
              >
                {line.excerpt || "空白待办"}
              </Link>
            </span>
            <Convert
              origin={group.origin}
              kind={group.source_type}
              line={line}
            />
          </div>
        );
      })}
      {issue && (
        <p role="alert">
          {issue} <Link to={link}>打开原文</Link>
        </p>
      )}
    </details>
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
  const [size, setSize] = useState(compact ? 3 : step);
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
          setList(result);
          setError("");
        }
      })
      .catch((e) => {
        if (valid) setError(message(e));
      });
    return () => {
      valid = false;
    };
  }, [revision, exclude, active]);
  if (!active) return null;
  return (
    <section className="capture-panel glass">
      <div className="capture-bar">
        <strong>文内待办</strong>
        {list && (
          <span>
            {list.pending} 未完成 · 共 {list.total} 项
          </span>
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
      {list?.items.slice(0, size).map((g) => (
        <TodoGroup key={g.source_id} group={g} />
      ))}
      {list && list.items.length > size && (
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
      node.scrollIntoView({ block: "center" });
      node.focus();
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

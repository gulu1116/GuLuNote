import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, write } from "../data/server";
import { uid, type Section } from "../data/types";
import { useLibrary } from "../data/context";
import { savePendingEditor } from "../data/pending-editor";
import { FolderSelect } from "./FolderPicker";
import { ErrorMessage } from "./Primitives";

export type ActionItem = {
  title: string;
  quote: string;
  due_date?: string | null;
};
type Created = { id: string; kind: "note" | "task"; item_index?: number };

export function AnalysisActions({
  requestId,
  text,
  items = [],
  noteId,
  defer = false,
}: {
  requestId: string;
  text: string;
  items?: ActionItem[];
  noteId?: string;
  defer?: boolean;
}) {
  const { reload, notify } = useLibrary();
  const [drafts, setDrafts] = useState(() =>
    items.map((i) => ({ ...i, plan: "", due: i.due_date || "" })),
  );
  const [title, setTitle] = useState("资料总结"),
    [body, setBody] = useState(text);
  const [section, setSection] = useState<Section>("inbox"),
    [folderId, setFolderId] = useState<string | null>(null);
  const [created, setCreated] = useState<Created[]>([]),
    [busy, setBusy] = useState(""),
    [error, setError] = useState("");
  // A long conversation should not issue an actions query per answer on load.
  const [requested, setRequested] = useState(!defer);
  useEffect(() => {
    if (!requested) return;
    let active = true;
    api(`/ai/requests/${requestId}/actions`)
      .then((r) => {
        if (active)
          setCreated(
            r.items.map((a: any) => ({
              id: a.entity_id,
              kind: a.entity_kind,
              item_index: a.item_index,
            })),
          );
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [requestId, requested]);
  const save = async (kind: "note" | "task", index = 0) => {
    setBusy(`${kind}:${index}`);
    setError("");
    try {
      const value =
        kind === "note"
          ? {
              kind,
              item_index: 0,
              title,
              body,
              folder_id:
                folderId ||
                (await api("/sections")).items.find(
                  (s: any) => s.code === section,
                )?.root_folder_id,
            }
          : {
              kind,
              item_index: index,
              title: drafts[index].title,
              plan_date: drafts[index].plan || null,
              due_date: drafts[index].due || null,
            };
      const key = `gulunote.action.${requestId}.${JSON.stringify(value)}`;
      const operation = sessionStorage.getItem(key) || uid();
      sessionStorage.setItem(key, operation);
      if (noteId) await savePendingEditor(noteId);
      const r = await write(`/ai/requests/${requestId}/actions`, {
        ...value,
        operation_id: operation,
      });
      sessionStorage.removeItem(key);
      setCreated((old) => (old.some((c) => c.id === r.id) ? old : [...old, r]));
      await reload();
      notify(
        r.already_created
          ? "已创建过，已为你找回原结果"
          : kind === "task"
            ? "已添加到计划与待办"
            : "已保存为新笔记",
      );
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };
  const patch = (index: number, value: Partial<(typeof drafts)[number]>) =>
    setDrafts((old) =>
      old.map((d, i) => (i === index ? { ...d, ...value } : d)),
    );
  return (
    <section className="analysis-actions" aria-label="使用 AI 结果">
      <ErrorMessage message={error} />
      {!!drafts.length && (
        <>
          <h3>待办建议</h3>
          <p className="inline-note">
            先核对原文和日期，再添加。未明确的日期留空，由你安排。
          </p>
          {drafts.map((item, i) => (
            <div className="ai-action-card" key={i}>
              <label>
                待办标题
                <input
                  className="form-input"
                  maxLength={512}
                  value={item.title}
                  onChange={(e) => patch(i, { title: e.target.value })}
                />
              </label>
              <blockquote>{item.quote}</blockquote>
              <div className="field-pair">
                <label>
                  计划日期
                  <input
                    className="form-input"
                    type="date"
                    value={item.plan}
                    onChange={(e) => patch(i, { plan: e.target.value })}
                  />
                </label>
                <label>
                  截止日期
                  <input
                    className="form-input"
                    type="date"
                    value={item.due}
                    onChange={(e) => patch(i, { due: e.target.value })}
                  />
                </label>
              </div>
              <button
                className="secondary"
                disabled={
                  !!busy ||
                  !item.title.trim() ||
                  created.some((c) => c.kind === "task" && c.item_index === i)
                }
                onClick={() => void save("task", i)}
              >
                {busy === `task:${i}`
                  ? "正在添加"
                  : created.some((c) => c.kind === "task" && c.item_index === i)
                    ? "已添加这项待办"
                    : "添加这项待办"}
              </button>
            </div>
          ))}
        </>
      )}
      <details
        onToggle={(e) => {
          if (e.currentTarget.open) setRequested(true);
        }}
      >
        <summary>保存为新笔记</summary>
        {requested && (
          <>
            <p className="inline-note">
              保存前可调整内容和位置。新笔记保留来源，原始笔记不变。
            </p>
            <label>
              新笔记标题
              <input
                className="form-input"
                maxLength={512}
                value={title}
                onChange={(e) => setTitle(e.target.value)}
              />
            </label>
            <label>
              整理内容
              <textarea
                className="form-input"
                rows={5}
                value={body}
                onChange={(e) => setBody(e.target.value)}
              />
            </label>
            <FolderSelect
              section={section}
              folderId={folderId}
              onChange={(s, f) => {
                setSection(s);
                setFolderId(f);
              }}
            />
            <button
              className="primary"
              disabled={
                !!busy ||
                !title.trim() ||
                !body.trim() ||
                created.some((c) => c.kind === "note")
              }
              onClick={() => void save("note")}
            >
              {busy === "note:0"
                ? "正在保存"
                : created.some((c) => c.kind === "note")
                  ? "已保存为笔记"
                  : "确认保存新笔记"}
            </button>
          </>
        )}
      </details>
      {!!created.length && (
        <div role="status">
          <p>已经创建的内容：</p>
          <ul>
            {created.map((c) => (
              <li key={c.id}>
                <Link
                  to={
                    c.kind === "note"
                      ? `/notes/${c.id}`
                      : `/planner?task=${c.id}`
                  }
                >
                  {c.kind === "note" ? "打开保存的笔记" : "打开已添加的待办"}
                </Link>
              </li>
            ))}
          </ul>
          <small>
            重复确认会返回同一项；如已手动删除，请到回收站或计划中核对。
          </small>
        </div>
      )}
    </section>
  );
}

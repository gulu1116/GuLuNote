import { useEffect, useId, useState } from "react";
import { Link } from "react-router-dom";
import { api, write } from "../data/session";
import { rootOptions } from "../data/listing";
import { uid, type Section } from "../data/types";
import { useLibrary } from "../data/context";
import { savePendingEditor } from "../data/pending-editor";
import { FolderSelect } from "./FolderPicker";
import { ErrorMessage, Icon, Modal } from "./Primitives";
import { folderPath } from "../lib/domain";

export type ActionItem = {
  title: string;
  quote: string;
  due_date?: string | null;
};
type Created = { id: string; kind: "note" | "task"; item_index?: number };

export function AnalysisActions({
  requestId,
  text,
  suggestedTitle,
  items = [],
  noteId,
  defer = false,
}: {
  requestId: string;
  text: string;
  suggestedTitle: string;
  items?: ActionItem[];
  noteId?: string;
  defer?: boolean;
}) {
  const { data, reload, notify } = useLibrary();
  const formId = useId();
  const [open, setOpen] = useState(false);
  const [drafts, setDrafts] = useState(() =>
    items.map((i) => ({ ...i, plan: "", due: i.due_date || "" })),
  );
  const [title, setTitle] = useState(
      () =>
        Array.from(suggestedTitle.trim().replace(/\s+/g, " "))
          .slice(0, 64)
          .join("") || "资料总结",
    ),
    [body, setBody] = useState(text);
  const [section, setSection] = useState<Section>("inbox"),
    [folderId, setFolderId] = useState<string | null>(null);
  const [created, setCreated] = useState<Created[]>(),
    [busy, setBusy] = useState(""),
    [error, setError] = useState("");
  const saved = created?.find((c) => c.kind === "note");
  const tasks = created?.filter((c) => c.kind === "task") ?? [];
  // 历史问答按需读取，避免打开长对话时每条回答都请求一次。
  useEffect(() => {
    if ((defer && !open) || created) return;
    let active = true;
    api(`/ai/requests/${requestId}/actions`)
      .then((r) => {
        if (!active) return;
        const rows: Created[] = r.items.map((a: any) => ({
          id: a.entity_id,
          kind: a.entity_kind,
          item_index: a.item_index,
        }));
        setCreated(rows);
        if (open && rows.some((c) => c.kind === "note")) {
          setOpen(false);
          notify("这条回答已保存，可直接打开笔记");
        }
      })
      .catch((e) => {
        if (!active) return;
        setOpen(false);
        setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [requestId, open, created, defer, notify]);
  const save = async (kind: "note" | "task", index = 0) => {
    setBusy(`${kind}:${index}`);
    setError("");
    try {
      const value =
        kind === "note"
          ? {
              kind,
              item_index: 0,
              title: title.trim(),
              body,
              folder_id:
                folderId || rootOptions().find((s) => s.code === section)?.id,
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
      setCreated((old = []) =>
        old.some((c) => c.id === r.id) ? old : [...old, r],
      );
      if (kind === "note") setOpen(false);
      notify(
        r.already_created
          ? "已创建过，已为你找回原结果"
          : kind === "task"
            ? "已添加到计划与待办"
            : "已保存为新笔记",
      );
      await reload();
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
      {!open && <ErrorMessage message={error} />}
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
                  tasks.some((c) => c.item_index === i)
                }
                onClick={() => void save("task", i)}
              >
                {busy === `task:${i}`
                  ? "正在添加"
                  : tasks.some((c) => c.item_index === i)
                    ? "已添加这项待办"
                    : "添加这项待办"}
              </button>
            </div>
          ))}
        </>
      )}
      {saved ? (
        <Link className="text-button note-action" to={`/notes/${saved.id}`}>
          <Icon name="check" />
          打开保存的笔记
        </Link>
      ) : (
        <button
          className="text-button note-action"
          disabled={!!busy || open}
          onClick={() => {
            setError("");
            setOpen(true);
          }}
        >
          <Icon name="book" />
          {open && !created ? "正在读取…" : "保存为新笔记"}
        </button>
      )}
      {open && created && !saved && (
        <Modal
          title="保存为新笔记"
          onClose={() => {
            if (!busy) setOpen(false);
          }}
          footer={
            <>
              <button
                type="button"
                className="secondary"
                disabled={!!busy}
                onClick={() => setOpen(false)}
              >
                取消
              </button>
              <button
                className="primary"
                form={formId}
                type="submit"
                disabled={!!busy || !title.trim() || !body.trim()}
              >
                {busy ? "正在保存…" : "保存笔记"}
              </button>
            </>
          }
        >
          <form
            id={formId}
            className="save-answer"
            onSubmit={(e) => {
              e.preventDefault();
              if (!busy && title.trim() && body.trim()) void save("note");
            }}
          >
            <fieldset disabled={!!busy}>
              <label>
                笔记标题
                <input
                  className="form-input"
                  maxLength={512}
                  value={title}
                  onChange={(e) => setTitle(e.target.value)}
                />
              </label>
              <label>
                笔记正文
                <textarea
                  className="form-input"
                  rows={7}
                  value={body}
                  onChange={(e) => setBody(e.target.value)}
                />
              </label>
              <details>
                <summary>
                  <span>{folderPath(data!.folders, folderId, section)}</span>
                  <span>更改位置</span>
                </summary>
                <FolderSelect
                  section={section}
                  folderId={folderId}
                  onChange={(s, f) => {
                    setSection(s);
                    setFolderId(f);
                  }}
                />
              </details>
            </fieldset>
            <p className="inline-note">原始资料链接会附在笔记末尾。</p>
            <ErrorMessage message={error} />
          </form>
        </Modal>
      )}
      {tasks.map((c) => (
        <Link
          className="text-button note-action"
          key={c.id}
          to={`/planner?task=${c.id}`}
        >
          <Icon name="check" />
          打开已添加的待办
        </Link>
      ))}
    </section>
  );
}

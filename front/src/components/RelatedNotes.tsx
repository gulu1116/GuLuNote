import { useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api } from "../data/server";
import { savePendingEditor } from "../data/pending-editor";
import { type Note } from "../data/types";
import { ErrorMessage } from "./Primitives";
import { referencedNotes } from "../lib/note-links";

type Related = {
  id: string;
  title: string;
  path: string[];
  reason: string;
  duplicate: boolean;
  excerpt: string;
  content_hash: string;
};
export function RelatedNotes({
  note,
  onInsert,
}: {
  note: Note;
  onInsert?: (text: string) => void;
}) {
  const navigate = useNavigate();
  const [items, setItems] = useState<Related[]>([]),
    [error, setError] = useState("");
  const [archived, setArchived] = useState(false),
    [ignored, setIgnored] = useState<string[]>([]),
    [busy, setBusy] = useState(false);
  useEffect(() => {
    let active = true;
    api(`/notes/${note.id}/related?include_archived=${archived}`)
      .then((r) => {
        if (active) setItems(r.items);
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [note.id, note.revision, archived]);
  const compare = async (target: string, workflow: string) => {
    setBusy(true);
    setError("");
    try {
      await savePendingEditor(note.id);
      navigate(`/assistant?notes=${note.id},${target}&workflow=${workflow}`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <details className="related-notes">
      <summary>相关资料与重复检查</summary>
      <p className="inline-note">
        依据已保存内容按词语匹配，最多 8
        条。共同词语只是一条线索，不能证明结论相同或互相冲突。
      </p>
      <label className="checkline">
        <input
          type="checkbox"
          checked={archived}
          onChange={(e) => setArchived(e.target.checked)}
        />
        包含已归档资料
      </label>
      <ErrorMessage message={error} />
      {!items.length && <p>暂未找到有足够共同词语的资料。</p>}
      {items
        .filter((n) => !ignored.includes(n.id + n.content_hash))
        .map((n) => (
          <article className="ai-action-card" key={n.id}>
            <Link to={`/notes/${n.id}`}>{n.title}</Link>
            <small> · {n.path.join(" / ")}</small>
            <p>{n.reason}</p>
            <blockquote>{n.excerpt}</blockquote>
            <div className="action-row">
              {onInsert && (
                <button
                  className="secondary"
                  disabled={referencedNotes(note.body).has(n.id)}
                  onClick={() =>
                    onInsert(
                      `[${n.title.replace(/[\[\]\\\r\n]/g, " ")}](note:${n.id})`,
                    )
                  }
                >
                  {referencedNotes(note.body).has(n.id)
                    ? "已建立引用"
                    : "在正文插入引用"}
                </button>
              )}
              <button
                className="text-button"
                disabled={busy}
                onClick={() => void compare(n.id, "compare")}
              >
                {n.duplicate ? "核对重复内容" : "比较两篇资料"}
              </button>
              <button
                className="text-button"
                disabled={busy}
                onClick={() => void compare(n.id, "decisions")}
              >
                梳理决策变化
              </button>
              <button
                className="text-button"
                onClick={() =>
                  setIgnored((old) => [...old, n.id + n.content_hash])
                }
              >
                本次忽略
              </button>
            </div>
          </article>
        ))}
    </details>
  );
}

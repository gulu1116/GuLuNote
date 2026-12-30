import { secondaryButton, textButton } from "./buttons";
import { useSubmission } from "../hooks/submission";
import { observeResult } from "../lib/observe";
import { useEffect, useMemo, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api } from "../data/session";
import { savePendingEditor } from "../data/pending-editor";
import { type Note } from "../data/types";
import { ErrorMessage } from "./Primitives";
import { referencedNotes } from "../lib/markdown-links";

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
  const [items, setItems] = useState<Related[]>([]);
  const [ignored, setIgnored] = useState<string[]>([]);
  const { busy, error, setError, submit } = useSubmission();
  useEffect(() => {
    return observeResult(
      api(`/notes/${note.id}/related?include_archived=false`),
      (r) => setItems(r.items),
      (e) => setError(e.message),
    );
  }, [note.id, note.revision]);
  const visible = items.filter((n) => !ignored.includes(n.id + n.content_hash));
  const source = onInsert && visible.length ? note.body : "";
  const links = useMemo(
    () => (source ? referencedNotes(source) : null),
    [source],
  );
  const compare = (target: string, workflow: string) =>
    submit(
      () => savePendingEditor(note.id),
      () =>
        navigate(`/assistant?notes=${note.id},${target}&workflow=${workflow}`),
    );
  return (
    <details className="related-notes" open>
      <summary>相关资料与重复检查</summary>
      <p className="inline-note">
        依据已保存内容按词语匹配，最多 8
        条。共同词语只是一条线索，不能证明结论相同或互相冲突。
      </p>
      <ErrorMessage message={error} />
      {!items.length && <p>暂未找到有足够共同词语的资料。</p>}
      {visible.map((n) => {
        const linked = links?.has(n.id) ?? false;
        return (
          <article className="ai-action-card" key={n.id}>
            <Link to={`/notes/${n.id}`}>{n.title}</Link>
            <small> · {n.path.join(" / ")}</small>
            <p>{n.reason}</p>
            <blockquote>{n.excerpt}</blockquote>
            <div className="action-row">
              {onInsert &&
                secondaryButton(
                  linked ? "已建立引用" : "在正文插入引用",
                  () =>
                    onInsert(
                      `[${n.title.replace(/[\[\]\\\r\n]/g, " ")}](note:${n.id})`,
                    ),
                  linked,
                )}
              {textButton(
                n.duplicate ? "核对重复内容" : "比较两篇资料",
                () => void compare(n.id, "compare"),
                busy,
              )}
              {textButton(
                "梳理决策变化",
                () => void compare(n.id, "decisions"),
                busy,
              )}
              {textButton("本次忽略", () =>
                setIgnored((old) => [...old, n.id + n.content_hash]),
              )}
            </div>
          </article>
        );
      })}
    </details>
  );
}

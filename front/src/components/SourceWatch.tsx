import { readDenied } from "../lib/network-errors";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../data/session";
import { writeRecoverable } from "../data/requests";
import { type KnowledgeCard, type KnowledgeSource } from "../lib/knowledge";
import { AnswerMarkdown } from "./MarkdownView";
import { WorkflowRunner } from "./WorkflowRunner";
import { ErrorMessage } from "./Primitives";
import { useLibrary } from "../data/context";
import { savePendingEditor } from "../data/pending-editor";
import { type Note } from "../data/types";
export function SourceDetails({ sources }: { sources: KnowledgeSource[] }) {
  return (
    <details className="source-watch">
      <summary>
        来源与变化{" "}
        {sources.filter((s) => s.status !== "current").length
          ? `· ${sources.filter((s) => s.status !== "current").length} 项需复核`
          : ""}
      </summary>
      {sources.map((s, i) => (
        <article key={i}>
          {s.status === "missing" ? (
            <p>来源当前不可用，旧摘录已隐藏。</p>
          ) : (
            <>
              <Link
                to={
                  s.kind === "project"
                    ? `/projects/${s.id}`
                    : s.kind === "task"
                      ? `/planner?task=${s.id}`
                      : s.kind === "pdf"
                        ? `/api/v1/assets/${s.id}/pdf`
                        : `/notes/${s.note_id}`
                }
              >
                {s.current_title || s.title}
              </Link>
              {s.metadata_changed && (
                <small> · 标题或位置变化，内容未因此判为过时</small>
              )}
              {s.status === "changed" ? (
                <>
                  <p>原依据：</p>
                  <blockquote>{s.excerpt}</blockquote>
                  <p>当前内容：</p>
                  <blockquote>{s.current_excerpt}</blockquote>
                </>
              ) : (
                <blockquote>{s.excerpt}</blockquote>
              )}
            </>
          )}
        </article>
      ))}
    </details>
  );
}
export function SourceWatch({ note }: { note: Note }) {
  const { reload, notify, disconnected } = useLibrary();
  const [cards, setCards] = useState<KnowledgeCard[]>([]),
    [refreshing, setRefreshing] = useState(""),
    [saving, setSaving] = useState(false),
    [error, setError] = useState("");
  useEffect(() => {
    if (disconnected) return;
    let active = true;
    api("/ai/cards?kind=summary&note_id=" + note.id)
      .then((r) => {
        if (active) {
          setCards(r.items);
          setError("");
        }
      })
      .catch((e) => {
        if (active) {
          if (readDenied(e)) {
            setCards([]);
            setRefreshing("");
          }
          setError(e.message);
        }
      });
    return () => {
      active = false;
    };
  }, [note.id, note.revision, disconnected]);
  if (!cards.length) return error ? <ErrorMessage message={error} /> : null;
  const changed = cards.some((c) => c.state !== "current");
  return (
    <section className="summary-watch">
      <p role={changed ? "status" : undefined}>
        {changed
          ? "这篇总结的原始资料有变化，请复核。"
          : "这篇总结保留了原始资料，当前未发现内容变化。"}
      </p>
      <ErrorMessage message={error} />
      {cards.map((c) => (
        <div key={c.id}>
          <SourceDetails sources={c.sources} />
          <button
            className="text-button"
            onClick={() => setRefreshing(refreshing === c.id ? "" : c.id)}
          >
            重新核对并生成总结
          </button>
          {refreshing === c.id && (
            <>
              {c.sources.some((s) => s.kind !== "note") && (
                <p>
                  这份总结包含 PDF 或待办来源。可以查看变化，并到 AI
                  助手按原范围重新提问、另存总结；当前直接替换只支持笔记来源。
                </p>
              )}
              <WorkflowRunner
                context={"summary." + c.id}
                workflow="project"
                scope={{
                  kind: "selected_notes",
                  note_ids: [
                    ...new Set(
                      c.sources
                        .filter(
                          (s) =>
                            s.status !== "missing" &&
                            s.kind === "note" &&
                            s.note_id,
                        )
                        .map((s) => s.note_id),
                    ),
                  ],
                }}
                prompt="请根据当前实际读取的原始资料重新整理这篇总结。保留否定和限制，列出不确定之处，每项保留来源。"
                button="生成更新草稿"
                prepare={async () => {
                  await savePendingEditor(note.id);
                  const target = await api("/notes/" + note.id);
                  return {
                    target_note_id: note.id,
                    target_revision: target.revision,
                  };
                }}
                disabled={
                  !c.sources.some((s) => s.status !== "missing" && s.note_id) ||
                  c.sources.some((s) => s.kind !== "note")
                }
              >
                {(job) => (
                  <>
                    <AnswerMarkdown body={job.result_json?.answer || ""} />
                    <button
                      className="primary"
                      disabled={saving}
                      onClick={() => {
                        setSaving(true);
                        void savePendingEditor(note.id)
                          .then(() =>
                            writeRecoverable(
                              `/ai/cards/${c.id}/refresh-summary`,
                              {
                                request_id: job.id,
                                expected_revision: job.target?.revision,
                              },
                              job.id,
                            ),
                          )
                          .then(async () => {
                            await reload();
                            setRefreshing("");
                            notify("总结已更新，原内容保存在版本历史中");
                          })
                          .catch((e) => setError(e.message))
                          .finally(() => setSaving(false));
                      }}
                    >
                      确认替换这篇总结并保留历史版本
                    </button>
                  </>
                )}
              </WorkflowRunner>
            </>
          )}
        </div>
      ))}
    </section>
  );
}

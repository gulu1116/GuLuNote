import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { WorkflowRunner } from "./WorkflowRunner";
import { api } from "../data/session";
import { writeRecoverable } from "../data/requests";
import { type Note } from "../data/types";
import { savePendingEditor } from "../data/pending-editor";
import { ErrorMessage } from "./Primitives";
function StudyPreview({
  jobId,
  cards,
}: {
  jobId: string;
  cards: { question: string; answer: string; quote: string }[];
}) {
  const [saved, setSaved] = useState(false),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  useEffect(() => {
    api("/ai/cards?kind=study&request_id=" + jobId)
      .then((r) => setSaved(r.items.length > 0))
      .catch((e) => setError(e.message));
  }, [jobId]);
  return (
    <div>
      <p>先核对这些题目和答案，再加入回顾。</p>
      {cards.map((c, i) => (
        <article className="ai-action-card" key={i}>
          <strong>{c.question}</strong>
          <p>{c.answer}</p>
          <blockquote>{c.quote}</blockquote>
        </article>
      ))}
      <ErrorMessage message={error} />
      <button
        className="primary"
        disabled={saved || busy}
        onClick={() => {
          setBusy(true);
          void writeRecoverable(
            "/ai/cards",
            { request_id: jobId, kind: "study" },
            jobId,
          )
            .then(() => setSaved(true))
            .catch((e) => setError(e.message))
            .finally(() => setBusy(false));
        }}
      >
        {saved ? "已加入回顾" : "确认加入学习回顾"}
      </button>{" "}
      <Link to="/knowledge?tab=study">查看学习回顾</Link>
    </div>
  );
}
export function StudyCards({ note }: { note: Note }) {
  return (
    <details>
      <summary>从当前笔记生成自测卡</summary>
      <p>答案必须有原文依据。确认后加入回顾，原笔记不变。</p>
      <WorkflowRunner
        context={"study." + note.id}
        workflow="study"
        scope={{ kind: "selected_notes", note_ids: [note.id] }}
        prepare={async () => {
          await savePendingEditor(note.id);
          return {};
        }}
        prompt="根据本篇实际读取的资料，生成3到5个适合自测的问题。答案使用原文，保留否定与限制，不足以出题时明确说明。"
        button="生成自测建议"
      >
        {(job) => (
          <StudyPreview
            key={job.id}
            jobId={job.id}
            cards={job.result_json?.cards || []}
          />
        )}
      </WorkflowRunner>
    </details>
  );
}

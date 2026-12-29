import { copyText } from "../lib/clipboard";
import { useState } from "react";
import { type Note } from "../data/types";
import { useLibrary } from "../data/context";
import { originalProof } from "../lib/scope-preview";
import { writeRecoverable } from "../data/requests";
import { write } from "../data/session";
import { savePendingEditor } from "../data/pending-editor";
import { WorkflowRunner } from "./WorkflowRunner";
import { Inspector } from "./Inspector";
import { ErrorMessage } from "./Primitives";
import { type WorkflowJob } from "../hooks/workflow-job";
export type EditorSelection = {
  from: number;
  to: number;
  text: string;
  prefix: string;
};
function RewritePreview({ job, note }: { job: WorkflowJob; note: Note }) {
  const { reload, notify } = useLibrary();
  const [draft, setDraft] = useState(job.result_json?.replacement || ""),
    [operation, setOperation] = useState(""),
    [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  const stale =
    String(note.revision) !== String(job.selection?.source_revision);
  const apply = async (action: "replace" | "append") => {
    setBusy(true);
    try {
      await savePendingEditor(note.id);
      const r = await writeRecoverable(
        "/ai/selection/apply",
        {
          request_id: job.id,
          ...originalProof(job.apply_origin),
          expected_revision: String(job.selection?.source_revision),
          action,
          replacement: draft,
        },
        job.id,
      );
      setOperation(r.id);
      await reload();
      notify("选段建议已应用，原内容已保留历史版本");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <section>
      <h3>原选段</h3>
      <blockquote>{job.selection?.quote}</blockquote>
      <label>
        建议稿（可编辑）
        <textarea
          className="form-input rewrite-draft"
          aria-label="选段建议稿"
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
        />
      </label>
      <p>{job.result_json?.answer}</p>
      <p className="inline-note">
        请核对数字、否定结论、引用和代码。应用前会再次检查原文是否变化。
      </p>
      <ErrorMessage message={error} />
      {stale && !operation && (
        <p role="status">原文已变化，请重新选择并生成建议。</p>
      )}
      <div className="action-row">
        <button
          className="primary"
          disabled={busy || stale || !!operation || !draft.trim()}
          onClick={() => void apply("replace")}
        >
          确认替换选段
        </button>
        <button
          className="secondary"
          disabled={busy || stale || !!operation || !draft.trim()}
          onClick={() => void apply("append")}
        >
          确认追加在选段后
        </button>
        <button
          className="secondary"
          onClick={() =>
            void copyText(draft).catch(() =>
              setError("复制失败，请手动选择建议稿复制"),
            )
          }
        >
          复制建议稿
        </button>
      </div>
      {operation && (
        <button
          className="secondary"
          disabled={busy}
          onClick={() => {
            setBusy(true);
            void savePendingEditor(note.id)
              .then(() => write("/ai/selection/" + operation + "/undo"))
              .then(async () => {
                await reload();
                setOperation("");
                notify("已撤销这次选段整理");
              })
              .catch((e) => setError(e.message))
              .finally(() => setBusy(false));
          }}
        >
          撤销这次选段整理
        </button>
      )}
    </section>
  );
}
export function SelectionRewrite({
  note,
  selection,
  onClose,
}: {
  note: Note;
  selection: EditorSelection | null;
  onClose: () => void;
}) {
  const [instruction, setInstruction] =
      useState("整理成清晰的步骤清单，保留原意。"),
    [context, setContext] = useState(false);
  return (
    <Inspector title="整理选段" onClose={onClose}>
      <p>在 Markdown 编辑区选中原文，再生成建议。选段之外的文字不会被替换。</p>
      {selection?.text ? (
        <blockquote>{selection.text}</blockquote>
      ) : (
        <p>请切换到 Markdown 编辑并选择一段原文。之前的建议仍可查看。</p>
      )}
      <label>
        整理要求
        <textarea
          className="form-input"
          aria-label="选段整理要求"
          value={instruction}
          maxLength={4000}
          onChange={(e) => setInstruction(e.target.value)}
        />
      </label>
      <label className="checkline">
        <input
          type="checkbox"
          checked={context}
          onChange={(e) => setContext(e.target.checked)}
        />
        附带选段前后各最多500字作为上下文
      </label>
      <WorkflowRunner
        context={"rewrite." + note.id}
        workflow="rewrite"
        scope={{ kind: "selected_notes", note_ids: [note.id] }}
        prompt={instruction}
        button="生成选段建议"
        disabled={!selection?.text}
        prepare={async () => {
          await savePendingEditor(note.id);
          if (!note.body.startsWith(selection!.prefix + selection!.text))
            throw Error("原文已变化，请重新选择选段");
          const start = Array.from(selection!.prefix).length;
          return {
            selection: {
              start,
              end: start + Array.from(selection!.text).length,
              quote: selection!.text,
              source_revision: String(note.revision),
              include_context: context,
            },
          };
        }}
      >
        {(job) => <RewritePreview key={job.id} job={job} note={note} />}
      </WorkflowRunner>
    </Inspector>
  );
}

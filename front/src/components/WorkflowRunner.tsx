import { useState, type ReactNode } from "react";
import { useWorkflowJob, type WorkflowJob } from "../hooks/workflow-job";
import { ProviderChoice } from "./ProviderChoice";
import {
  type Provider,
  providerReady,
  providerStatus,
  aiPhase,
} from "../lib/providers";
import { ErrorMessage } from "./Primitives";
export function WorkflowRunner({
  context,
  workflow,
  scope,
  selection,
  prompt,
  button,
  disabled = false,
  prepare,
  children,
}: {
  context: string;
  workflow: "project" | "study" | "rewrite" | "collection";
  scope: Record<string, unknown>;
  selection?: Record<string, unknown>;
  prompt: string;
  button: string;
  disabled?: boolean;
  prepare?: () => Promise<Record<string, unknown>>;
  children: (job: WorkflowJob) => ReactNode;
}) {
  const [preparing, setPreparing] = useState(false),
    [prepareError, setPrepareError] = useState("");
  const [provider, setProvider] = useState<Provider>();
  const task = useWorkflowJob(context);
  const ready = providerReady(provider, false);
  return (
    <section className="workflow-runner">
      <ProviderChoice onSelect={setProvider} needsAgent={false} />
      {!ready && (
        <p className="inline-note">
          {provider
            ? providerStatus(provider, false)
            : "请选择已有的 AI 服务。"}
        </p>
      )}
      <button
        className="primary"
        disabled={
          !ready || task.busy || preparing || disabled || !prompt.trim()
        }
        onClick={() =>
          void (async () => {
            setPreparing(true);
            setPrepareError("");
            try {
              const extra = await prepare?.();
              await task.start({
                workflow,
                question: prompt,
                scope,
                selection,
                provider_id: provider!.id,
                expected_provider_revision: String(provider!.revision),
                mode: "basic",
                ...extra,
              });
            } catch (e) {
              setPrepareError((e as Error).message);
            } finally {
              setPreparing(false);
            }
          })()
        }
      >
        {task.submitting ? "正在提交" : button}
      </button>
      {task.busy && (
        <p role="status">
          {aiPhase(task.job?.phase)}。关闭后可回到这里继续查看。
          <button className="text-button" onClick={() => void task.cancel()}>
            停止生成
          </button>
        </p>
      )}
      <ErrorMessage
        message={
          prepareError ||
          task.error ||
          (["failed", "needs_confirmation", "cancelled"].includes(
            task.job?.state || "",
          )
            ? task.job?.error || "本次生成未完成，可以核对后重试。"
            : "")
        }
      />
      {task.job?.state === "completed" && (
        <>
          <p className="inline-note">
            建议稿 · {task.job.provider_snapshot?.display_name} ·{" "}
            {task.job.provider_snapshot?.model} ·{" "}
            {new Date(task.job.created_at).toLocaleString()}
          </p>
          {children(task.job)}
        </>
      )}
    </section>
  );
}

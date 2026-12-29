import { answerSources, answerPresentation } from "../lib/question-materials";
import { useMemo } from "react";
import { AnswerSources } from "./AnswerSources";
import { copyText } from "../lib/clipboard";
import { demoMode } from "../data/repository";
import { useNavigate } from "react-router-dom";
import type { Answer, Evidence } from "../data/types";
import { aiErrorMessage } from "../lib/ai-errors";
import { aiPhase } from "../lib/providers";
import { ErrorMessage, Icon } from "./Primitives";
import { AnswerMarkdown } from "./MarkdownView";
import { AnalysisActions } from "./AnalysisActions";
export type Entry = {
  id: string;
  serverId?: string;
  question: string;
  answer?: Answer;
  error?: string;
  status: string;
  provider: string;
  scope: string;
  global?: boolean;
  createdAt: string;
  phase?: string;
};
export function entry(r: any): Entry {
  const result = r.result_json;
  return {
    id: r.id,
    question: r.question,
    status: r.state,
    error:
      r.error || result?.error
        ? aiErrorMessage(r.error || result?.error)
        : undefined,
    provider: r.provider_snapshot
      ? [r.provider_snapshot.display_name, r.provider_snapshot.model]
          .filter(Boolean)
          .join(" · ")
      : "之前的服务（未记录原模型）",
    scope: r.scope_label,
    global: !!r.scope_json?.include_global,
    createdAt: r.created_at,
    phase: r.phase,
    answer:
      r.state === "completed" && result?.answer
        ? {
            context: r.context_summary,
            requestId: r.id,
            sessionId: r.session_id,
            text: result.answer,
            mock: !!result.mock,
            agentSteps: result.agent_steps?.length,
            evidence: answerSources(r),
          }
        : undefined,
  };
}

export function ConversationMessages({
  entries,
  busy,
  elapsed,
  ready,
  locked,
  timezone,
  setEvidence,
  setError,
  reselect,
  retryGlobal,
  submit,
}: {
  entries: Entry[];
  busy: string;
  elapsed: number;
  ready: boolean;
  locked: boolean;
  timezone?: string;
  setEvidence: (e: Evidence) => void;
  setError: (message: string) => void;
  reselect: (question: string) => void;
  retryGlobal?: (question: string) => void;
  submit: (question: string) => Promise<void>;
}) {
  const navigate = useNavigate();
  return (
    <>
      {entries.map((item) => (
        <article className="conversation-entry" key={item.id}>
          <div className="question-bubble">{item.question}</div>
          <p className="inline-note reply-meta">
            <Icon name="spark" /> {item.provider} · {item.scope} ·{" "}
            {new Date(item.createdAt).toLocaleString("zh-CN", {
              timeZone: timezone,
            })}
          </p>
          {item.answer && (
            <Reply
              answer={item.answer}
              question={item.question}
              global={item.global}
              setEvidence={setEvidence}
              setError={setError}
            />
          )}
          {item.answer &&
            retryGlobal &&
            !item.global &&
            !item.answer.evidence.length && (
              <button
                className="text-button"
                disabled={locked || !ready}
                onClick={() => retryGlobal(item.question)}
              >
                用全局依据重试
              </button>
            )}
          {item.error && <ErrorMessage message={item.error} />}
          {item.status === "cancelled" && !item.error && (
            <p role="status">已停止，本次未得到完整回答。</p>
          )}
          {item.status === "sources_deleted" && (
            <p role="alert">相关资料已删除，这条回答已失效。</p>
          )}
          {["queued", "generating"].includes(item.status) && (
            <p role="status">
              {aiPhase(item.phase)}
              {item.id === busy ? ` · 已等待 ${elapsed} 秒` : ""}。
              <button
                className="text-button"
                onClick={() => navigate("/activity")}
              >
                查看后台任务
              </button>
            </p>
          )}
          {item.status === "needs_confirmation" && (
            <>
              <p role="status">
                需要重新确认。请重新选择资料，核对发送预览后再确认发送。
              </p>
              <button
                className="secondary"
                disabled={!ready || locked}
                onClick={() => reselect(item.question)}
              >
                重新选择资料
              </button>
            </>
          )}
          {["failed", "cancelled"].includes(item.status) && (
            <button
              className="secondary"
              disabled={!ready || locked}
              onClick={() => void submit(item.question)}
            >
              用当前配置重试
            </button>
          )}
        </article>
      ))}
    </>
  );
}

function Reply({
  answer,
  question,
  global,
  setEvidence,
  setError,
}: {
  answer: Answer;
  question: string;
  global?: boolean;
  setEvidence: (e: Evidence) => void;
  setError: (message: string) => void;
}) {
  const display = useMemo(
    () => answerPresentation(answer.text, answer.evidence),
    [answer],
  );
  const { context, evidence, requestId } = answer;
  const totals = context?.task_summary;
  return (
    <div className="answer-body">
      {totals && (
        <section className="answer-totals" aria-label="任务统计">
          {context?.range_start && (
            <small>
              {context.range_start} 至 {context.range_end}
            </small>
          )}
          <div>
            <span>
              共 <b>{totals.total}</b> 项
            </span>
            <span>
              已完成 <b>{totals.completed}</b>
            </span>
            <span>
              未完成 <b>{totals.pending}</b>
            </span>
            <span>
              已取消 <b>{totals.cancelled}</b>
            </span>
          </div>
        </section>
      )}
      <AnswerMarkdown body={display.lead ?? display.text} />
      {display.details && (
        <details className="answer-inventory">
          <summary>展开详细清单</summary>
          <AnswerMarkdown body={display.details} />
        </details>
      )}
      {answer.mock && <p className="inline-note">模拟结果 · 未调用外部模型</p>}
      <AnswerSources answer={answer} global={global} onSelect={setEvidence} />
      <div className="answer-tools">
        <button
          className="text-button"
          onClick={() =>
            copyText(display.text).catch(() =>
              setError("复制失败，请选中文字复制。"),
            )
          }
        >
          复制回答
        </button>
        {!demoMode &&
          requestId &&
          evidence.length > 0 &&
          !evidence.some((e) => e.unavailable) && (
            <AnalysisActions
              defer
              key={requestId}
              requestId={requestId}
              text={display.text}
              suggestedTitle={question}
            />
          )}
      </div>
    </div>
  );
}

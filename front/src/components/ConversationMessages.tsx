import {
  answerSources,
  globalCoverage,
  materialNames,
} from "../lib/question-materials";
import { copyText } from "../lib/clipboard";
import { demoMode } from "../data/repository";
import { useNavigate } from "react-router-dom";
import type { Answer, Evidence } from "../data/types";
import { aiErrorMessage } from "../lib/ai-errors";
import { aiPhase } from "../lib/providers";
import { ErrorMessage } from "./Primitives";
import { MarkdownView } from "./MarkdownView";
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
          <p className="inline-note">
            {item.provider} · {item.scope} ·{" "}
            {new Date(item.createdAt).toLocaleString("zh-CN", {
              timeZone: timezone,
            })}
          </p>
          {item.answer && (
            <div className="answer-body">
              <MarkdownView body={item.answer.text} />
              <div className="action-row">
                <button
                  className="text-button"
                  onClick={() =>
                    copyText(item.answer!.text).catch(() =>
                      setError("复制失败，请选中文字复制。"),
                    )
                  }
                >
                  复制回答
                </button>
                {item.answer.evidence.map((e) => (
                  <button
                    className="citation"
                    key={e.id}
                    disabled={e.unavailable}
                    onClick={() => setEvidence(e)}
                  >
                    {e.id} · {materialNames[e.sourceKind || "note"] || "资料"} ·{" "}
                    {e.unavailable ? "来源已变化或不可用" : e.title}
                  </button>
                ))}
              </div>
              {retryGlobal && !item.global && !item.answer.evidence.length && (
                <button
                  className="text-button"
                  disabled={locked || !ready}
                  onClick={() => retryGlobal(item.question)}
                >
                  用全局依据重试
                </button>
              )}
              {!demoMode &&
                item.answer.requestId &&
                item.answer.evidence.length > 0 &&
                !item.answer.evidence.some((e) => e.unavailable) && (
                  <AnalysisActions
                    key={item.answer.requestId}
                    requestId={item.answer.requestId}
                    text={item.answer.text}
                  />
                )}
              {item.answer.context && (
                <div className="inline-note">
                  {item.global &&
                    globalCoverage(item.answer.context).map((line) => (
                      <p key={line}>{line}</p>
                    ))}
                  {!item.global && !!item.answer.context.projects_read && (
                    <p>
                      本次读取 {item.answer.context.projects_read}{" "}
                      个项目的基本信息，未展开关联资料。
                    </p>
                  )}
                  {!item.global && !!item.answer.context.tasks_available && (
                    <p>
                      本次提供待办 {item.answer.context.tasks_read} /{" "}
                      {item.answer.context.tasks_available} 项。
                      {item.answer.context.tasks_read <
                        item.answer.context.tasks_available &&
                        "其余待办未包含在本次回答中。"}
                    </p>
                  )}
                  {item.answer.context.pdf?.map((d) => (
                    <p key={d.asset_id}>
                      {d.name}：本机处理 {d.processed_pages} / {d.total_pages}{" "}
                      页；本次仅提供第 {d.selected_pages.join("、")} 页片段
                      {d.partial ? "；部分文件内容尚未识别" : ""}。
                    </p>
                  ))}
                </div>
              )}
              {item.answer.agentSteps !== undefined && (
                <p className="inline-note">
                  已完成 {item.answer.agentSteps} 次资料查阅
                </p>
              )}
              {item.answer.mock && (
                <p className="inline-note">模拟结果 · 未调用外部模型</p>
              )}
            </div>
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

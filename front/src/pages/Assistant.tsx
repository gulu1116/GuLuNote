import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { ConnectionHint } from "../components/ConnectionHint";
import { ProviderChoice } from "../components/ProviderChoice";
import { api, write, resetConversation } from "../data/server";
import { useLibrary } from "../data/context";
import {
  type Answer,
  type Evidence,
  type QuestionOptions,
  sectionNames,
  uid,
} from "../data/types";
import { askLibrary, demoMode } from "../data/repository";
import { folderPath, notesInScope } from "../lib/domain";
import { ScopePicker } from "../components/ScopePicker";
import { aiErrorMessage } from "../lib/ai-errors";
import {
  type Provider,
  providerReady,
  providerStatus,
  aiPhase,
} from "../lib/providers";
import { PageHead, Modal, ErrorMessage } from "../components/Primitives";
import { PdfSources } from "../components/PdfSources";
import { AnalysisActions } from "../components/AnalysisActions";
import { Conversations, type Conversation } from "../components/Conversations";
import { MarkdownView } from "../components/MarkdownView";

type Entry = {
  id: string;
  question: string;
  answer?: Answer;
  error?: string;
  status: string;
  provider: string;
  scope: string;
  createdAt: string;
  phase?: string;
};
function entry(r: any): Entry {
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
      ? `${r.provider_snapshot.display_name} · ${r.provider_snapshot.model}`
      : "之前的服务（未记录原模型）",
    scope: r.scope_label,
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
            evidence: (r.evidence || [])
              .filter((e: any) =>
                (result.citations || []).includes(e.evidence_id),
              )
              .map((e: any) => ({
                id: e.evidence_id,
                noteId: e.note_id || "",
                sourceKind: e.source_kind,
                metadata: e.metadata_json || undefined,
                assetId: e.source_kind === "pdf" ? e.source_id : undefined,
                taskId: e.source_kind === "task" ? e.source_id : undefined,
                page: e.source_kind === "pdf" ? Number(e.anchor) : undefined,
                title: e.title,
                path: e.path_json.join(" / "),
                quote: e.excerpt,
                revision: e.source_revision,
              })),
          }
        : undefined,
  };
}
const workflowPrompts = {
  general: "",
  compare:
    "请对比这些资料的结论、原句、记录时间和适用条件。列出相同点与可能冲突，区分事实和推测，不自行决定哪篇正确，每项保留来源。",
  decisions:
    "请梳理这些资料中的决策变化：时间、选择、原因、依据和未解决问题。区分事件日期与笔记修改时间，没有依据的因果留作待确认，每项保留来源。",
  weekly:
    "请回顾本周资料中的新知识、反复出现的问题、未解决问题、未完成行动与值得重读的资料。只概括实际读取的资料和待办，保留来源，说明覆盖不足之处。",
};
type SavedView = {
  question?: string;
  mode?: "basic" | "agent";
  collectionId?: string;
  workflow?: QuestionOptions["workflow"];
  pdfIds?: string[];
  includeTasks?: boolean;
  id: string;
  scope: string;
  selected: string[];
  archived: boolean;
  providerId?: string;
  providerRevision?: string;
};
function savedView(): SavedView | null {
  const params = new URLSearchParams(location.search);
  const workflow = params.get("workflow") as QuestionOptions["workflow"];
  if (
    params.has("notes") ||
    params.has("collection") ||
    (workflow && workflow in workflowPrompts)
  )
    return {
      id: "",
      scope:
        params.has("notes") || params.has("collection") ? "selected" : "all",
      selected: (params.get("notes") || "").split(",").filter(Boolean),
      collectionId: params.get("collection") || undefined,
      archived: false,
      workflow: workflow && workflow in workflowPrompts ? workflow : "general",
      includeTasks: workflow === "weekly",
    };
  try {
    return JSON.parse(
      sessionStorage.getItem("gulunote.assistant.view") || "null",
    );
  } catch {
    return null;
  }
}
export function Assistant() {
  const { data } = useLibrary();
  const navigate = useNavigate();
  const [initial] = useState(savedView);
  useEffect(() => {
    const params = new URLSearchParams(location.search);
    if (
      params.has("notes") ||
      params.has("workflow") ||
      params.has("collection")
    )
      navigate("/assistant", { replace: true });
  }, [navigate]);
  const [sessionId, setSessionId] = useState(initial?.id || "");
  const [requestMode, setRequestMode] = useState<"basic" | "agent">(
    initial?.mode || "basic",
  );
  const [workflow, setWorkflow] = useState<QuestionOptions["workflow"]>(
    initial?.workflow || "general",
  );
  const [pdfIds, setPdfIds] = useState<string[]>(initial?.pdfIds || []);
  const [includeTasks, setIncludeTasks] = useState(
    initial?.includeTasks || false,
  );
  const [question, setQuestion] = useState(
      initial?.question ??
        (initial?.workflow ? workflowPrompts[initial.workflow] : ""),
    ),
    [scope, setScope] = useState(initial?.scope || "all"),
    [selected, setSelected] = useState<string[]>(initial?.selected || []),
    [scopeOpen, setScopeOpen] = useState(false);
  const [draftScope, setDraftScope] = useState("all");
  const [draftSelected, setDraftSelected] = useState<string[]>([]);
  const [provider, setProvider] = useState<Provider>(),
    [entries, setEntries] = useState<Entry[]>([]),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(""),
    [elapsed, setElapsed] = useState(0),
    [evidence, setEvidence] = useState<Evidence | null>(null);
  const resumingProvider = useRef("");
  const controller = useRef<AbortController | null>(null);
  const notesKey = data!.notes.map((n) => n.id).join(",");
  useEffect(() => {
    setSelected((old) =>
      old.filter((id) => data!.notes.some((n) => n.id === id)),
    );
  }, [notesKey]);
  const waiting = entries.some((e) =>
    ["queued", "generating"].includes(e.status),
  );
  useEffect(() => {
    if (demoMode || busy || !sessionId) return;
    let active = true;
    const load = () =>
      api("/ai/history?session_id=" + encodeURIComponent(sessionId))
        .then((r) => {
          if (active) setEntries(r.items.map(entry));
        })
        .catch((e) => {
          if (active) setError(e.message);
        });
    void load();
    const timer = waiting ? setInterval(load, 1500) : undefined;
    window.addEventListener("focus", load);
    return () => {
      active = false;
      clearInterval(timer);
      window.removeEventListener("focus", load);
    };
  }, [busy, notesKey, waiting, sessionId]);
  useEffect(() => () => controller.current?.abort(), []);
  useEffect(() => {
    if (!busy) return;
    setElapsed(0);
    const timer = setInterval(() => setElapsed((v) => v + 1), 1000);
    return () => clearInterval(timer);
  }, [busy]);
  const [includeArchived, setIncludeArchived] = useState(
    initial?.archived || false,
  );
  useEffect(() => {
    sessionStorage.setItem(
      "gulunote.assistant.view",
      JSON.stringify({
        id: sessionId,
        scope,
        selected,
        archived: includeArchived,
        providerId: provider?.id,
        providerRevision: provider?.revision,
        workflow,
        question,
        mode: requestMode,
        pdfIds,
        includeTasks,
      }),
    );
  }, [
    sessionId,
    scope,
    selected.join(","),
    includeArchived,
    provider?.id,
    provider?.revision,
    workflow,
    question,
    requestMode,
    pdfIds.join(","),
    includeTasks,
  ]);
  useEffect(() => {
    if (!initial?.collectionId) return;
    let active = true;
    api("/ai/collections")
      .then((r) => {
        const c = r.items.find((c: any) => c.id === initial.collectionId);
        if (!c) throw Error("合集已删除");
        return write("/ai/collections/preview", { filters: c.filters_json });
      })
      .then((r) => {
        if (active) {
          setSelected(r.note_ids);
          setScope("selected");
        }
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [initial?.collectionId]);
  const newTopic = () => {
    resetConversation();
    setSessionId("");
    setEntries([]);
    setError("");
  };
  const selectConversation = async (c: Conversation) => {
    try {
      const sections = (await api("/sections")).items;
      const nextScope =
        c.scope.kind === "selected_notes"
          ? "selected"
          : c.scope.kind === "folder"
            ? c.scope.folder_id!
            : c.scope.kind === "section"
              ? sections.find((s: any) => s.id === c.scope.section_id)?.code ||
                "all"
              : "all";
      const p = (await api("/providers")).items.find(
        (p: Provider) => p.id === c.provider_id,
      );
      if (p) {
        resumingProvider.current = p.id;
        localStorage.setItem("gulunote.provider", p.id);
        window.dispatchEvent(new Event("gulunote:providers"));
      }
      resetConversation();
      setEntries([]);
      setScope(nextScope);
      setSelected(c.scope.note_ids || []);
      setIncludeArchived(!!c.scope.include_archived);
      setSessionId(c.id);
      setWorkflow(c.workflow || "general");
      setRequestMode(c.mode || "basic");
      setPdfIds(c.scope.pdf_asset_ids || []);
      setIncludeTasks(!!c.scope.include_tasks);
      setError("");
      if (!p || String(p.revision) !== c.provider_revision)
        setError(
          "这段对话的服务配置已变化，可以查看记录；请开始新话题后继续提问。",
        );
    } catch (e) {
      setError((e as Error).message);
    }
  };
  const chooseProvider = (p: Provider | undefined) => {
    if (resumingProvider.current === p?.id) resumingProvider.current = "";
    else if (
      provider &&
      (p?.id !== provider.id || p?.revision !== provider.revision)
    )
      newTopic();
    setProvider(p);
  };
  const folder = data!.folders.find((f) => f.id === scope);
  const scopeName =
    scope === "selected"
      ? `已选 ${selected.length} 篇笔记`
      : scope === "all"
        ? "全知识库"
        : (sectionNames as Record<string, string>)[scope] ||
          data!.notes.find((n) => n.id === scope)?.title ||
          (folder
            ? folderPath(data!.folders, folder.id, folder.section)
            : "请选择范围");
  const ready = demoMode || providerReady(provider, requestMode === "agent");
  const submit = async (retry?: string) => {
    const text = retry || question.trim();
    if (!text || busy || !ready || (scope === "selected" && !selected.length))
      return;
    const id = uid(),
      abort = new AbortController();
    controller.current = abort;
    setBusy(id);
    setError("");
    setQuestion("");
    const current: Entry = {
      id,
      question: text,
      status: "generating",
      provider: provider
        ? `${provider.display_name} · ${provider.model}`
        : "演示服务",
      scope: scopeName,
      createdAt: new Date().toISOString(),
    };
    setEntries((items) => [...items, current]);
    try {
      const answer = await askLibrary(
        text,
        scope === "selected" ? selected : scope,
        data!,
        abort.signal,
        (r) => {
          if (r.session_id) setSessionId(r.session_id);
          setEntries((items) =>
            items.map((e) => (e.id === id ? { ...e, phase: r.phase } : e)),
          );
        },
        includeArchived,
        sessionId || undefined,
        { workflow, pdfIds, includeTasks, mode: requestMode },
      );
      if (answer.sessionId) setSessionId(answer.sessionId);
      setEntries((items) =>
        items.map((e) =>
          e.id === id ? { ...e, answer, status: "completed" } : e,
        ),
      );
    } catch (e) {
      setEntries((items) =>
        items.map((item) =>
          item.id === id
            ? {
                ...item,
                error:
                  (e as Error).name === "AbortError"
                    ? "已停止，本次未得到完整回答。"
                    : (e as Error).message,
                status: abort.signal.aborted ? "cancelled" : "failed",
              }
            : item,
        ),
      );
    } finally {
      setBusy("");
    }
  };
  const availableNotes = notesInScope(
    data!.notes,
    data!.folders,
    scope === "selected" ? selected : scope,
    includeArchived,
  );
  const allowedAssets = data!.assets.filter((a) =>
    availableNotes.some((n) => n.id === a.noteId),
  );
  const assetKey = allowedAssets.map((a) => a.id).join(",");
  useEffect(() => {
    setPdfIds((old) => {
      const next = old.filter((id) => allowedAssets.some((a) => a.id === id));
      return next.length === old.length ? old : next;
    });
  }, [assetKey]);
  return (
    <section className="content-panel assistant-page">
      <PageHead
        kicker=""
        title="AI 助手"
        description="在指定的笔记范围内检索和回答，每条回答保留自己的来源。"
      />
      {!demoMode && (
        <ProviderChoice
          onSelect={chooseProvider}
          needsAgent={requestMode === "agent"}
        />
      )}
      {!demoMode && (
        <Conversations
          current={sessionId}
          busy={!!busy}
          version={entries.map((e) => e.status).join(",")}
          onSelect={(c) => void selectConversation(c)}
        />
      )}
      {!demoMode && (
        <ConnectionHint provider={provider} agent={requestMode === "agent"} />
      )}
      <div className="assistant-options">
        <label>
          回答方式{" "}
          <select
            className="secondary"
            aria-label="回答方式"
            value={requestMode}
            disabled={!!busy}
            onChange={(e) => {
              newTopic();
              setRequestMode(e.target.value as "basic" | "agent");
            }}
          >
            <option value="basic">基础问答</option>
            <option value="agent">增强检索</option>
          </select>
        </label>
        <label>
          用途{" "}
          <select
            className="secondary"
            aria-label="资料使用方式"
            value={workflow}
            disabled={!!busy}
            onChange={(e) => {
              const key = e.target.value as keyof typeof workflowPrompts;
              newTopic();
              setWorkflow(key);
              setQuestion(workflowPrompts[key]);
              if (key === "weekly") setIncludeTasks(true);
            }}
          >
            <option value="general">自由提问</option>
            <option value="compare">比较资料</option>
            <option value="decisions">梳理决策</option>
            <option value="weekly">回顾本周</option>
          </select>
        </label>
      </div>
      <div className="scope-bar">
        <span className="tag">范围：{scopeName}</span>
        <button
          className="text-button"
          disabled={!!busy}
          onClick={() => {
            setDraftScope(scope);
            setDraftSelected(selected);
            setScopeOpen(true);
          }}
        >
          调整范围
        </button>
        <button
          className="text-button"
          disabled={!!busy}
          onClick={() => {
            newTopic();
            setQuestion("");
          }}
        >
          新话题
        </button>
      </div>
      <details className="assistant-sources">
        <summary>附件与资料选项</summary>
        {!demoMode && (
          <>
            <label className="checkline">
              <input
                type="checkbox"
                checked={includeTasks}
                disabled={!!busy}
                onChange={(e) => {
                  newTopic();
                  setIncludeTasks(e.target.checked);
                }}
              />
              包含所选范围的待办（最多 4
              项，优先未完成；全库范围含未关联笔记的待办）
            </label>
            <PdfSources
              assets={allowedAssets}
              selected={pdfIds}
              disabled={!!busy}
              onChange={(ids) => {
                newTopic();
                setPdfIds(ids);
              }}
            />
          </>
        )}
        <details className="scope-preview">
          <summary>本次可查阅 {availableNotes.length} 篇笔记</summary>
          <p className="inline-note">
            模型会按问题检索下面范围的资料，每次最多 8 份来源（含 PDF
            页和待办），回答列出实际引用。不会自动修改笔记、目录或标签。
          </p>
          <ul>
            {availableNotes.map((n) => (
              <li key={n.id}>
                {n.title}{" "}
                <small>
                  {folderPath(data!.folders, n.folderId, n.section)}
                </small>
              </li>
            ))}
          </ul>
        </details>
      </details>
      <ErrorMessage message={error} />
      <div className="conversation" aria-label="问答记录">
        {entries.map((item) => (
          <article className="conversation-entry" key={item.id}>
            <div className="question-bubble">{item.question}</div>
            <p className="inline-note">
              {item.provider} · {item.scope} ·{" "}
              {new Date(item.createdAt).toLocaleString("zh-CN")}
            </p>
            {item.answer && (
              <div className="answer-body">
                <MarkdownView body={item.answer.text} />
                <div className="action-row">
                  <button
                    className="text-button"
                    onClick={() =>
                      navigator.clipboard
                        .writeText(item.answer!.text)
                        .catch(() => setError("复制失败，请选中文字复制。"))
                    }
                  >
                    复制回答
                  </button>
                  {item.answer.evidence.map((e) => (
                    <button
                      className="citation"
                      key={e.id}
                      onClick={() => setEvidence(e)}
                    >
                      {e.id} · {e.title}
                    </button>
                  ))}
                </div>
                {!demoMode &&
                  item.answer.requestId &&
                  item.answer.evidence.length > 0 && (
                    <AnalysisActions
                      key={item.answer.requestId}
                      requestId={item.answer.requestId}
                      text={item.answer.text}
                    />
                  )}
                {item.answer.context && (
                  <div className="inline-note">
                    {!!item.answer.context.tasks_available && (
                      <p>
                        本次提供待办 {item.answer.context.tasks_read} /{" "}
                        {item.answer.context.tasks_available}{" "}
                        项。其余待办未包含在本次回答中。
                      </p>
                    )}
                    {item.answer.context.pdf.map((d) => (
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
            {["failed", "cancelled", "needs_confirmation"].includes(
              item.status,
            ) && (
              <button
                className="secondary"
                disabled={!ready || !!busy}
                onClick={() => void submit(item.question)}
              >
                用当前配置重试
              </button>
            )}
          </article>
        ))}
      </div>
      <form
        className="question-input"
        onSubmit={(e) => {
          e.preventDefault();
          void submit();
        }}
      >
        <textarea
          aria-label="问题"
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          placeholder="输入问题；可以继续追问或开始新话题"
        />
        {busy ? (
          <button
            type="button"
            className="secondary"
            onClick={() => controller.current?.abort()}
          >
            停止回答
          </button>
        ) : (
          <button
            className="primary"
            disabled={
              !question.trim() ||
              !ready ||
              (scope === "selected" && !selected.length)
            }
          >
            发送问题
          </button>
        )}
      </form>
      {scopeOpen && (
        <Modal title="问答范围" onClose={() => setScopeOpen(false)}>
          <p>新问题使用所选范围，已有回答保留原范围标识。</p>
          <ScopePicker
            includeArchived={includeArchived}
            value={draftScope}
            selected={draftSelected}
            onChange={setDraftScope}
            onSelect={setDraftSelected}
          />
          <button
            className="primary"
            disabled={draftScope === "selected" && !draftSelected.length}
            onClick={() => {
              setScope(draftScope);
              setSelected(draftSelected);
              newTopic();
              setScopeOpen(false);
            }}
          >
            确认范围
          </button>
        </Modal>
      )}
      {evidence && (
        <Modal side title="来源段落" onClose={() => setEvidence(null)}>
          <h3>{evidence.title}</h3>
          <small>{evidence.path}</small>
          <p className="inline-note">
            来源版本 {evidence.revision}
            {evidence.metadata?.updated_at
              ? ` · 笔记修改时间 ${new Date(evidence.metadata.updated_at).toLocaleString("zh-CN")}`
              : ""}
            {evidence.metadata?.partial ? " · 本次只读取相关片段" : ""}
          </p>
          <blockquote>{evidence.quote}</blockquote>
          {evidence.sourceKind === "pdf" ? (
            <a
              className="primary"
              href={`/api/v1/assets/${evidence.assetId}/pdf#page=${evidence.page}`}
              target="_blank"
              rel="noreferrer"
            >
              打开 PDF 第 {evidence.page} 页
            </a>
          ) : evidence.sourceKind === "task" ? (
            <button
              className="primary"
              onClick={() => navigate(`/planner?task=${evidence.taskId}`)}
            >
              打开来源待办
            </button>
          ) : !data!.notes.some((n) => n.id === evidence.noteId) ? (
            <p>来源已删除。</p>
          ) : (
            <>
              <p className="inline-note">显示回答时引用的资料快照。</p>
              <button
                className="primary"
                onClick={() =>
                  navigate(
                    `/notes/${evidence.noteId}?highlight=${encodeURIComponent(evidence.quote.slice(0, 40))}`,
                  )
                }
              >
                打开来源笔记
              </button>
            </>
          )}
        </Modal>
      )}
    </section>
  );
}

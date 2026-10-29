import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { ProviderChoice } from "../components/ServerAI";
import { api, resetConversation } from "../data/server";
import { useLibrary } from "../data/context";
import { type Answer, type Evidence, sectionNames, uid } from "../data/types";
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
                noteId: e.note_id,
                title: e.title,
                path: e.path_json.join(" / "),
                quote: e.excerpt,
                revision: e.source_revision,
              })),
          }
        : undefined,
  };
}
type SavedView = {
  id: string;
  scope: string;
  selected: string[];
  archived: boolean;
  providerId?: string;
  providerRevision?: string;
};
function savedView(): SavedView | null {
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
  const [sessionId, setSessionId] = useState(initial?.id || "");
  const [question, setQuestion] = useState(""),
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
      }),
    );
  }, [
    sessionId,
    scope,
    selected.join(","),
    includeArchived,
    provider?.id,
    provider?.revision,
  ]);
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
  const ready = demoMode || providerReady(provider);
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
  return (
    <section className="content-panel assistant-page">
      <PageHead
        kicker=""
        title="AI 助手"
        description="在指定的笔记范围内检索和回答，每条回答保留自己的来源。"
      />
      {!demoMode && <ProviderChoice onSelect={chooseProvider} />}
      {!demoMode && (
        <Conversations
          current={sessionId}
          busy={!!busy}
          version={entries.map((e) => e.status).join(",")}
          onSelect={(c) => void selectConversation(c)}
        />
      )}
      {!ready && (
        <div className="ai-setup">
          <h2>{provider ? providerStatus(provider) : "先连接一个 AI 服务"}</h2>
          <p>
            完成登录或 API
            配置、选择模型和对应测试后，即可提问。其他笔记功能可以继续使用。
          </p>
          <button className="primary" onClick={() => navigate("/settings/ai")}>
            登录 Codex 账号
          </button>{" "}
          <button
            className="secondary"
            onClick={() => navigate("/settings/ai?add=api")}
          >
            添加 API 服务
          </button>
        </div>
      )}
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
      <label className="checkline">
        <input
          type="checkbox"
          checked={includeArchived}
          disabled={!!busy}
          onChange={(e) => {
            newTopic();
            setIncludeArchived(e.target.checked);
            if (!e.target.checked)
              setSelected((old) =>
                old.filter(
                  (id) => !data!.notes.find((n) => n.id === id)?.archivedAt,
                ),
              );
          }}
        />
        问答包含已归档笔记
      </label>
      <details className="scope-preview">
        <summary>本次可查阅 {availableNotes.length} 篇笔记</summary>
        <p className="inline-note">
          模型会按问题检索和读取下面范围内的资料，回答会列出实际引用的来源。不会自动修改笔记、目录或标签。
        </p>
        <ul>
          {availableNotes.map((n) => (
            <li key={n.id}>
              {n.title}{" "}
              <small>{folderPath(data!.folders, n.folderId, n.section)}</small>
            </li>
          ))}
        </ul>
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
        {!demoMode && !ready && (
          <p className="ai-input-hint" role="status">
            {provider
              ? `当前状态：${providerStatus(provider)}。请先完成设置中的模型和能力测试。`
              : "请先连接 AI 服务并选择模型。"}
            <button
              type="button"
              className="text-button"
              onClick={() => navigate("/settings/ai")}
            >
              去设置
            </button>
          </p>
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
          <blockquote>{evidence.quote}</blockquote>
          {!data!.notes.some((n) => n.id === evidence.noteId) ? (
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

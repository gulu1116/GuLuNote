import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { ProviderChoice } from "../components/ServerAI";
import { api, resetConversation } from "../data/server";
import { useLibrary } from "../data/context";
import { type Answer, type Evidence, sectionNames, uid } from "../data/types";
import { askLibrary, demoMode } from "../data/repository";
import { folderPath } from "../lib/domain";
import { aiErrorMessage } from "../lib/ai-errors";
import {
  type Provider,
  providerReady,
  providerStatus,
  aiPhase,
} from "../lib/providers";
import { PageHead, Modal, ErrorMessage } from "../components/Primitives";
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
export function Assistant() {
  const { data } = useLibrary();
  const navigate = useNavigate();
  const [question, setQuestion] = useState(""),
    [scope, setScope] = useState("all"),
    [selected, setSelected] = useState<string[]>([]),
    [scopeOpen, setScopeOpen] = useState(false),
    [query, setQuery] = useState("");
  const [draftScope, setDraftScope] = useState("all");
  const [draftSelected, setDraftSelected] = useState<string[]>([]);
  const [provider, setProvider] = useState<Provider>(),
    [entries, setEntries] = useState<Entry[]>([]),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(""),
    [elapsed, setElapsed] = useState(0),
    [evidence, setEvidence] = useState<Evidence | null>(null);
  const controller = useRef<AbortController | null>(null);
  const notesKey = data!.notes.map((n) => n.id).join(",");
  const waiting = entries.some((e) =>
    ["queued", "generating"].includes(e.status),
  );
  useEffect(() => {
    if (demoMode || busy) return;
    let active = true;
    const load = () =>
      api("/ai/history")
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
  }, [busy, notesKey, waiting]);
  useEffect(() => () => controller.current?.abort(), []);
  useEffect(() => {
    if (!busy) return;
    setElapsed(0);
    const timer = setInterval(() => setElapsed((v) => v + 1), 1000);
    return () => clearInterval(timer);
  }, [busy]);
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
        (r) =>
          setEntries((items) =>
            items.map((e) => (e.id === id ? { ...e, phase: r.phase } : e)),
          ),
      );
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
  const matching = data!.notes.filter((n) =>
    `${n.title} ${folderPath(data!.folders, n.folderId, n.section)}`
      .toLowerCase()
      .includes(query.toLowerCase()),
  );
  return (
    <section className="content-panel assistant-page">
      <PageHead
        kicker=""
        title="AI 助手"
        description="在指定的笔记范围内检索和回答，每条回答保留自己的来源。"
      />
      {!demoMode && <ProviderChoice onSelect={setProvider} />}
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
            setQuery("");
            setScopeOpen(true);
          }}
        >
          调整范围
        </button>
        <button
          className="text-button"
          disabled={!!busy}
          onClick={() => {
            resetConversation();
            setQuestion("");
          }}
        >
          新话题
        </button>
      </div>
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
          <input
            className="form-input"
            aria-label="查找问答资料"
            placeholder="按名称或完整路径查找"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
          <select
            className="form-input"
            aria-label="问答范围"
            value={draftScope}
            onChange={(e) => setDraftScope(e.target.value)}
          >
            <option value="all">全知识库</option>
            <option value="selected">指定多篇笔记</option>
            {Object.entries(sectionNames).map(([id, name]) => (
              <option value={id} key={id}>
                {name}
              </option>
            ))}
            <optgroup label="目录">
              {data!.folders
                .filter((f) =>
                  folderPath(data!.folders, f.id, f.section)
                    .toLowerCase()
                    .includes(query.toLowerCase()),
                )
                .map((f) => (
                  <option key={f.id} value={f.id}>
                    {folderPath(data!.folders, f.id, f.section)}
                  </option>
                ))}
            </optgroup>
            <optgroup label="单篇笔记">
              {matching.map((n) => (
                <option key={n.id} value={n.id}>
                  {folderPath(data!.folders, n.folderId, n.section)} / {n.title}
                </option>
              ))}
            </optgroup>
          </select>
          {draftScope === "selected" && (
            <fieldset className="scope-notes">
              <legend>已选 {draftSelected.length} 篇笔记</legend>
              {matching.map((n) => (
                <label className="checkline" key={n.id}>
                  <input
                    type="checkbox"
                    checked={draftSelected.includes(n.id)}
                    onChange={(e) => {
                      setDraftSelected(
                        e.target.checked
                          ? [...draftSelected, n.id]
                          : draftSelected.filter((id) => id !== n.id),
                      );
                    }}
                  />
                  {n.title}
                  <small>
                    {folderPath(data!.folders, n.folderId, n.section)}
                  </small>
                </label>
              ))}
            </fieldset>
          )}
          <button
            className="primary"
            disabled={draftScope === "selected" && !draftSelected.length}
            onClick={() => {
              setScope(draftScope);
              setSelected(draftSelected);
              resetConversation();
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

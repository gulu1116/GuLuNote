import { ProviderChoice } from "../components/ServerAI";
import { resetConversation } from "../data/server";
import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useLibrary } from "../data/context";
import { type Answer, type Evidence, sectionNames } from "../data/types";
import { askLibrary, demoMode } from "../data/repository";
import { folderPath } from "../lib/domain";
import { PageHead, Modal, ErrorMessage } from "../components/Primitives";
import { MarkdownView } from "../components/MarkdownView";
export function Assistant() {
  const { data } = useLibrary();
  const navigate = useNavigate();
  const [question, setQuestion] = useState(""),
    [submitted, setSubmitted] = useState(""),
    [scope, setScope] = useState("all"),
    [selectedNotes, setSelectedNotes] = useState<string[]>([]),
    [scopeOpen, setScopeOpen] = useState(false),
    [answer, setAnswer] = useState<Answer | null>(null),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [evidence, setEvidence] = useState<Evidence | null>(null);
  const abort = useRef<AbortController | null>(null);
  useEffect(() => {
    resetConversation();
  }, []);
  useEffect(() => () => abort.current?.abort(), []);
  const scopeName =
    scope === "selected"
      ? `已选 ${selectedNotes.length} 篇笔记`
      : scope === "all"
        ? "全知识库"
        : (sectionNames as Record<string, string>)[scope] ||
          data!.notes.find((n) => n.id === scope)?.title ||
          folderPath(data!.folders, scope, "work");
  const submit = async () => {
    if (!question.trim() || busy) return;
    const controller = new AbortController();
    abort.current = controller;
    setBusy(true);
    setError("");
    setSubmitted(question);
    try {
      setAnswer(
        await askLibrary(
          question,
          scope === "selected" ? selectedNotes : scope,
          data!,
          controller.signal,
        ),
      );
    } catch (e) {
      setError(
        (e as Error).name === "AbortError"
          ? "已停止，问题与已完成回答已保留。"
          : (e as Error).message,
      );
    } finally {
      setBusy(false);
    }
  };
  const initial = !answer && !submitted;
  return (
    <section className="content-panel glass">
      <PageHead
        kicker="THINK WITH SOURCES"
        title="让答案，回到它的来处"
        description="回答旁保留来源；知识库没有充分依据时，明确说明。"
      />
      <div className="scope-bar">
        {!demoMode && <ProviderChoice />}
        <span className="tag">范围：{scopeName}</span>
        <span>
          服务商与模型：{demoMode ? "Mock · 演示检索" : "当前服务配置"}
        </span>
        <button
          className="text-button"
          disabled={busy}
          onClick={() => setScopeOpen(true)}
        >
          调整范围
        </button>
      </div>
      <div className="answer-grid">
        <div className="answer-body">
          {initial && !demoMode ? (
            <p>请选择范围与服务商，再发送问题。</p>
          ) : initial ? (
            <>
              <div className="question-bubble">
                自动保存和手动保存有什么区别？
              </div>
              <h2>它们保护的是不同的时刻。</h2>
              <p>
                自动保存持续提交当前内容，让你不必时时记着按按钮。手动保存把此刻留下，形成以后可以恢复的版本。
                <button
                  className="citation"
                  onClick={() =>
                    setEvidence({
                      id: "E1",
                      noteId: "note-4",
                      title: "Markdown 编辑器的保存边界",
                      path: "工作 / 技术笔记",
                      quote:
                        data!.notes.find((n) => n.id === "note-4")?.body ||
                        "来源已删除",
                      revision: 1,
                    })
                  }
                >
                  E1
                </button>
              </p>
              <p>
                浏览器中的草稿与服务端已经保存的内容，需要用不同状态明确区分。
              </p>
              <p className="inline-note">
                以上为示例回答。发送问题后，会按当前范围执行
                {demoMode ? "本地关键词检索演示" : "已配置的问答请求"}。
              </p>
            </>
          ) : (
            <>
              <div className="question-bubble">{submitted}</div>
              {answer && (
                <>
                  <p>{answer.text}</p>
                  {answer.agentSteps !== undefined && (
                    <p className="inline-note">
                      知识库 Agent 已完成 {answer.agentSteps} 次资料查阅。
                    </p>
                  )}
                  {answer.evidence.map((e) => (
                    <div key={e.id}>
                      <blockquote>{e.quote}</blockquote>
                      <button
                        className="citation"
                        onClick={() => setEvidence(e)}
                      >
                        {e.id} · {e.title}
                      </button>
                    </div>
                  ))}
                  {answer.mock && (
                    <p className="inline-note">
                      Mock 演示结果 · 未调用外部模型
                    </p>
                  )}
                </>
              )}
            </>
          )}
          <ErrorMessage message={error} />
          {busy && <p role="status">正在查找资料与回答…</p>}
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
              placeholder="继续提问，或换一个值得细想的问题…"
            />
            {busy ? (
              <button
                type="button"
                className="secondary"
                onClick={() => abort.current?.abort()}
              >
                停止回答
              </button>
            ) : (
              <button
                className="primary"
                disabled={
                  !question.trim() ||
                  (scope === "selected" && !selectedNotes.length)
                }
              >
                发送问题
              </button>
            )}
          </form>
        </div>
        <aside className="sources">
          <h2>依据与来源</h2>
          {(
            answer?.evidence ||
            data!.notes
              .filter((n) => n.id === "note-4")
              .map((n) => ({
                id: "E1",
                noteId: n.id,
                title: n.title,
                path: folderPath(data!.folders, n.folderId, n.section),
                quote: n.body,
                revision: n.revision,
              }))
          ).map((e) => (
            <button
              className="evidence-card"
              key={e.id}
              onClick={() => setEvidence(e)}
            >
              <span className="tag">{e.id}</span>
              <h3>{e.title}</h3>
              <small>{e.path}</small>
              <p>{e.quote.replace(/^#.*\n/, "").slice(0, 70)}</p>
            </button>
          ))}
        </aside>
      </div>
      {scopeOpen && (
        <Modal title="问答范围" onClose={() => setScopeOpen(false)}>
          <p>选择后，新的问题仅使用该范围；原范围的回答和引用会清空。</p>
          <select
            className="form-input"
            aria-label="问答范围"
            value={scope}
            onChange={(e) => {
              setScope(e.target.value);
              resetConversation();
              setAnswer(null);
              setSubmitted("");
              setError("");
            }}
          >
            <option value="all">全知识库</option>
            <option value="selected">指定多篇笔记</option>
            {Object.entries(sectionNames).map(([id, t]) => (
              <option key={id} value={id}>
                {t}
              </option>
            ))}
            <optgroup label="目录">
              {data!.folders.map((f) => (
                <option key={f.id} value={f.id}>
                  {folderPath(data!.folders, f.id, f.section)}
                </option>
              ))}
            </optgroup>
            <optgroup label="单篇笔记">
              {data!.notes.map((n) => (
                <option key={n.id} value={n.id}>
                  {n.title}
                </option>
              ))}
            </optgroup>
          </select>
          {scope === "selected" && (
            <fieldset>
              <legend>选择问答笔记（至少一篇）</legend>
              {data!.notes.map((n) => (
                <label className="checkline" key={n.id}>
                  <input
                    type="checkbox"
                    checked={selectedNotes.includes(n.id)}
                    onChange={(e) => {
                      setSelectedNotes(
                        e.target.checked
                          ? [...selectedNotes, n.id]
                          : selectedNotes.filter((id) => id !== n.id),
                      );
                      resetConversation();
                      setAnswer(null);
                      setSubmitted("");
                      setError("");
                    }}
                  />
                  {n.title}
                </label>
              ))}
            </fieldset>
          )}
          <button className="primary" onClick={() => setScopeOpen(false)}>
            确认范围
          </button>
        </Modal>
      )}
      {evidence && (
        <Modal title="来源段落" onClose={() => setEvidence(null)}>
          <span className="tag">{evidence.id}</span>
          <h3>{evidence.title}</h3>
          <small>{evidence.path}</small>
          <blockquote>{evidence.quote}</blockquote>
          {!data!.notes.some((n) => n.id === evidence.noteId) ? (
            <ErrorMessage message="来源笔记已删除，保留引用时的原文快照。" />
          ) : (
            <>
              {data!.notes.find((n) => n.id === evidence.noteId)?.revision !==
                evidence.revision && (
                <p className="inline-note">
                  来源已更新，这里显示回答时引用的内容。
                </p>
              )}
              <button
                className="secondary"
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

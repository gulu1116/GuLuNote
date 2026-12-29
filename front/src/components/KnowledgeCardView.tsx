import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { type KnowledgeCard } from "../lib/knowledge";
import { write } from "../data/session";
import { SourceDetails } from "./SourceWatch";
import { AnswerMarkdown } from "./MarkdownView";
import { ErrorMessage } from "./Primitives";
export function KnowledgeCardView({
  card,
  offline,
  onRefresh,
  onRegenerate,
}: {
  card: KnowledgeCard;
  offline: boolean;
  onRefresh: () => Promise<void>;
  onRegenerate: (c: KnowledgeCard) => void;
}) {
  const [notes, setNotes] = useState(card.payload.user_notes || ""),
    [dirty, setDirty] = useState(false),
    [editing, setEditing] = useState(false),
    [draftQuestion, setQuestion] = useState<string>(),
    [draftAnswer, setAnswer] = useState<string>(),
    [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  // A source can become unavailable without a card revision change.
  const question = draftQuestion ?? card.payload.question ?? "";
  const answer = draftAnswer ?? card.payload.answer ?? "";
  const base = useRef(card.revision);
  useEffect(() => {
    if (!dirty) {
      setNotes(card.payload.user_notes || "");
      setQuestion(undefined);
      setAnswer(undefined);
      base.current = card.revision;
    }
  }, [card.id, card.revision, dirty]);
  const modify = async (
    fields: Record<string, unknown>,
    revision = card.revision,
  ) => {
    setBusy(true);
    try {
      await write(
        "/ai/cards/" + card.id,
        { expected_revision: revision, ...fields },
        "PUT",
      );
      await onRefresh();
      setDirty(false);
      setError("");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const edit = () => {
    if (!dirty) base.current = card.revision;
    setDirty(true);
  };
  const canReview =
    card.state === "current" && !card.payload.paused && !offline && !busy;
  return (
    <article className="knowledge-card">
      <h3>{card.title}</h3>
      <p className="inline-note">
        {new Date(card.updated_at).toLocaleString()} ·{" "}
        {offline
          ? "离线缓存，来源状态待联网复核"
          : card.state === "changed"
            ? "来源有变化，等待复核"
            : card.state === "missing"
              ? "来源不可用，旧内容已隐藏"
              : "来源当前有效"}
      </p>
      {card.kind === "project" && (
        <>
          <AnswerMarkdown body={card.body} />
          {card.scope_warning && <p role="status">{card.scope_warning}</p>}
          {!!card.history?.length && (
            <details>
              <summary>以前的接续版本（最近10次）</summary>
              {card.history.map((h) => (
                <details key={h.revision}>
                  <summary>{new Date(h.updated_at).toLocaleString()}</summary>
                  {h.body ? (
                    <AnswerMarkdown body={h.body} />
                  ) : (
                    <p>来源不可用，旧内容已隐藏。</p>
                  )}
                  <SourceDetails sources={h.sources} />
                </details>
              ))}
            </details>
          )}
          <h4>当前关联待办</h4>
          {card.tasks.length ? (
            <ul>
              {card.tasks.map((t) => (
                <li key={t.id}>
                  <Link to={"/planner?task=" + t.id}>
                    {t.done ? "已完成" : "未完成"} · {t.title}
                  </Link>
                </li>
              ))}
            </ul>
          ) : (
            <p>这个范围没有可显示的关联待办。</p>
          )}
          <button
            className="secondary"
            disabled={offline || busy}
            onClick={() => onRegenerate(card)}
          >
            重新生成接续草稿
          </button>
        </>
      )}
      {card.kind === "summary" && (
        <Link to={"/notes/" + card.note_id}>打开总结并复核</Link>
      )}
      {card.kind === "study" && (
        <>
          <p>
            {card.payload.paused
              ? "已暂停"
              : `下次回顾：${card.payload.due_date || "待安排"}`}
          </p>
          <details>
            <summary>显示答案与原文</summary>
            <p>{card.body}</p>
          </details>
          <div className="action-row">
            <button
              className="primary"
              disabled={!canReview}
              onClick={() => void modify({ review: "remembered" })}
            >
              记住了
            </button>
            <button
              className="secondary"
              disabled={!canReview}
              onClick={() => void modify({ review: "again" })}
            >
              还要看
            </button>
            <button
              className="secondary"
              disabled={offline || busy}
              onClick={() => void modify({ paused: !card.payload.paused })}
            >
              {card.payload.paused ? "恢复回顾" : "暂停回顾"}
            </button>
            <button
              className="text-button"
              onClick={() => setEditing(!editing)}
            >
              编辑卡片
            </button>
          </div>
          {card.state !== "current" && (
            <p>请打开原文复核，必要时生成新卡；旧卡可暂停或删除。</p>
          )}
          {editing && (
            <fieldset disabled={offline || busy}>
              <label>
                问题
                <input
                  className="form-input"
                  value={question}
                  onChange={(e) => {
                    edit();
                    setQuestion(e.target.value);
                  }}
                />
              </label>
              <label>
                答案
                <textarea
                  className="form-input"
                  value={answer}
                  onChange={(e) => {
                    edit();
                    setAnswer(e.target.value);
                  }}
                />
              </label>
              <button
                className="secondary"
                disabled={!question.trim() || !answer.trim()}
                onClick={() =>
                  void modify(
                    { question, answer, user_notes: notes },
                    base.current,
                  )
                }
              >
                保存人工修改
              </button>
            </fieldset>
          )}
        </>
      )}
      <SourceDetails sources={card.sources} />
      <details>
        <summary>个人备注</summary>
        <textarea
          className="form-input"
          aria-label={"个人备注：" + card.title}
          disabled={offline || busy}
          value={notes}
          maxLength={10000}
          onChange={(e) => {
            edit();
            setNotes(e.target.value);
          }}
        />
        {dirty && base.current !== card.revision && (
          <p role="status">卡片已有新版本，请核对后保存；当前草稿保留。</p>
        )}
        <button
          className="secondary"
          disabled={offline || busy || !dirty}
          onClick={() => void modify({ user_notes: notes }, base.current)}
        >
          保存备注
        </button>
        <button
          className="text-button"
          disabled={!dirty}
          onClick={() => {
            setDirty(false);
            setNotes(card.payload.user_notes || "");
          }}
        >
          恢复已保存的备注
        </button>
      </details>
      <ErrorMessage message={error} />
      <button
        className="text-button danger"
        disabled={offline || busy}
        onClick={() => {
          setBusy(true);
          void write(`/ai/cards/${card.id}/delete`, {
            expected_revision: card.revision,
          })
            .then(onRefresh)
            .catch((e) => setError(e.message))
            .finally(() => setBusy(false));
        }}
      >
        删除卡片，保留原笔记
      </button>
    </article>
  );
}

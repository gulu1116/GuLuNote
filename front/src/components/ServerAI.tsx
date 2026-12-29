import { useEffect, useState } from "react";
import { write } from "../data/session";
import { submitAI } from "../data/requests";
import { Inspector } from "./Inspector";
import { ErrorMessage } from "./Primitives";
import { type Note } from "../data/types";
import { useLibrary } from "../data/context";
import {
  type Provider,
  providerReady,
  providerStatus,
  aiPhase,
} from "../lib/providers";
import { Link, useNavigate } from "react-router-dom";
import { AnalysisOptions } from "./AnalysisOptions";
import { OrganizationHistory } from "./OrganizationHistory";
import {
  analysisNotice,
  useNoteAnalysis,
  applyAnalysis,
} from "../lib/analysis";
import { RelatedNotes } from "./RelatedNotes";
import { StudyCards } from "./StudyCards";
import { RememberClassification } from "./ClassificationPreferences";
import { AnalysisActions } from "./AnalysisActions";
import { aiErrorMessage } from "../lib/ai-errors";
export { ProviderChoice } from "./ProviderChoice";
import { ProviderChoice } from "./ProviderChoice";
export function ServerAnalysis({
  note,
  onClose,
  onInsert,
}: {
  onInsert?: (text: string) => void;
  note: Note;
  onClose: () => void;
}) {
  const { result, active, current, refresh, loadError } = useNoteAnalysis(
    note.id,
  );
  const [error, setError] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [provider, setProvider] = useState<Provider>();
  const [mode, setMode] = useState<"basic" | "agent">("basic");
  const [folder, setFolder] = useState("");
  const [selectedTags, setSelectedTags] = useState<string[]>([]);
  const [tab, setTab] = useState("归类");
  const [clock, setClock] = useState(Date.now());
  const { reload, notify } = useLibrary();
  const navigate = useNavigate();
  const busy = submitting || !!active;
  const ready = providerReady(provider, mode === "agent");
  const output = result?.result_json;
  const applied = result?.analysis.state === "applied";
  const stale =
    !!result && result.analysis.source_revision !== String(note.revision);
  const changedTags = selectedTags.filter((t) => !note.tags.includes(t));
  const hasChanges =
    (!!folder && folder !== note.folderId) || changedTags.length > 0;
  useEffect(() => {
    setFolder("");
    setSelectedTags([]);
  }, [result?.id]);
  useEffect(() => {
    if (!active) return;
    const timer = setInterval(() => setClock(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [active?.id]);
  const start = async () => {
    if (!provider || busy) return;
    setSubmitting(true);
    setError("");
    const key = `gulunote.analysis.${note.id}.${note.revision}.${provider.id}.${provider.revision}.${mode}`;
    try {
      await submitAI(
        key,
        {
          expected_provider_revision: String(provider.revision),
          note_id: note.id,
          source_revision: String(note.revision),
          provider_id: provider.id,
          mode,
        },
        "/ai/analyses",
        { review: false },
      );
      await refresh();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSubmitting(false);
    }
  };
  const apply = async () => {
    if (!result || !output || !hasChanges) return;
    setSubmitting(true);
    setError("");
    try {
      await applyAnalysis(result, folder, changedTags);
      await reload();
      await refresh();
      setFolder("");
      setSelectedTags([]);
      notify("已应用所选目录与标签，正文保持原样");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSubmitting(false);
    }
  };
  return (
    <Inspector title="笔记助手" onClose={onClose}>
      <div className="inspector-tabs" role="tablist" aria-label="笔记助手用途">
        {["归类", "相关", "行动"].map((t) => (
          <button
            key={t}
            role="tab"
            aria-selected={tab === t}
            className="secondary"
            onClick={() => setTab(t)}
          >
            {t}
          </button>
        ))}
      </div>
      {tab === "归类" && (
        <>
          <p>{analysisNotice}</p>
          <ProviderChoice
            onSelect={setProvider}
            needsAgent={mode === "agent"}
            disabled={busy}
          />
          <label>
            分析方式
            <select
              className="form-input"
              value={mode}
              aria-label="分析方式"
              disabled={busy}
              onChange={(e) => setMode(e.target.value as "basic" | "agent")}
            >
              <option value="basic">基础分析：完整读取当前笔记</option>
              <option value="agent">分步分析：读取并核查资料</option>
            </select>
          </label>
          {!ready && (
            <p className="ai-input-hint" role="status">
              {provider
                ? `${providerStatus(provider, mode === "agent")}。请完成对应设置后继续。`
                : "请选择 AI 服务。"}
              <button
                className="text-button"
                onClick={() =>
                  navigate(
                    `/settings/ai?returnTo=${encodeURIComponent(`/notes/${note.id}?analysis=1`)}`,
                  )
                }
              >
                完成 AI 设置
              </button>
            </p>
          )}
          <ErrorMessage
            message={error || loadError}
            retry={() => void refresh().catch((e) => setError(e.message))}
          />
          <button
            className="primary"
            disabled={busy || !ready}
            onClick={() => void start()}
          >
            {submitting
              ? "正在提交"
              : active
                ? "正在分析"
                : output
                  ? "重新分析"
                  : "确认分析"}
          </button>
          {active && (
            <div role="status" className="inline-note">
              <p>
                {aiPhase(active.phase)} · 已等待{" "}
                {Math.max(
                  0,
                  Math.floor(
                    (clock - new Date(active.created_at).getTime()) / 1000,
                  ),
                )}{" "}
                秒
              </p>
              {!!active.progress_total && (
                <p>
                  已读取 {active.progress_current || 0} /{" "}
                  {active.progress_total} 段
                </p>
              )}
              <p>关闭后可继续查看同一项任务。</p>
              <button
                className="secondary"
                onClick={() =>
                  void write(`/ai/requests/${active.id}/cancel`)
                    .then(refresh)
                    .catch((e) => setError(e.message))
                }
              >
                停止分析
              </button>
            </div>
          )}
          {current && !active && current.state !== "completed" && (
            <p role="alert">
              本次分析未完成：{aiErrorMessage(current.error || current.state)}
              。已有结果保留。
            </p>
          )}
          {output && result && (
            <div className="analysis-result">
              <p className="inline-note">
                {output.mock ? "模拟结果" : "分析结果"} ·{" "}
                {new Date(result.created_at).toLocaleString("zh-CN")}
                <br />
                {result.provider_snapshot?.display_name} ·{" "}
                {result.provider_snapshot?.model} · 来源版本{" "}
                {result.analysis.source_revision}
              </p>
              {output.coverage && (
                <p className="inline-note">
                  {output.coverage.complete
                    ? "已完整读取"
                    : "部分分析：未读取完整正文"}{" "}
                  · {output.coverage.read_characters} /{" "}
                  {output.coverage.total_characters} 字符
                </p>
              )}
              {applied ? (
                <>
                  <p role="status">所选整理建议已应用。</p>
                  <Link
                    to={`/sections/${note.section}/folders/${note.folderId || "root"}`}
                  >
                    打开当前目录
                  </Link>
                  <RememberClassification
                    noteId={note.id}
                    keyword={output.keywords?.[0] || ""}
                  />
                </>
              ) : (
                stale && (
                  <p role="alert">
                    正文或笔记位置已更新，重新分析后再应用建议。
                  </p>
                )
              )}
              <AnalysisOptions
                result={result}
                note={note}
                value={{ folder, tags: selectedTags }}
                disabled={busy || applied || stale}
                onChange={(value) => {
                  setFolder(value.folder);
                  setSelectedTags(value.tags);
                }}
              />
              <button
                className="primary"
                disabled={busy || applied || stale || !hasChanges}
                onClick={() => void apply()}
              >
                确认归类
                {hasChanges
                  ? `（${Number(!!folder)} 个位置、${changedTags.length} 个标签）`
                  : ""}
              </button>
            </div>
          )}
        </>
      )}
      {tab === "行动" && output && result && (
        <AnalysisActions
          key={result.id}
          requestId={result.id}
          text={output.summary}
          suggestedTitle={note.title + " · 摘要"}
          items={output.action_items}
          noteId={note.id}
        />
      )}
      {tab === "相关" && <RelatedNotes note={note} onInsert={onInsert} />}
      {tab === "行动" && <StudyCards note={note} />}
      {tab === "行动" && !output && (
        <p>先在归类页分析笔记，再查看原句支持的行动建议。</p>
      )}
      {tab === "归类" && (
        <details>
          <summary>整理记录</summary>
          <OrganizationHistory noteId={note.id} />
        </details>
      )}
    </Inspector>
  );
}

import { useEffect, useState } from "react";
import { api, write } from "../data/server";
import { Modal, ErrorMessage } from "./Primitives";
import { type Note, uid } from "../data/types";
import { useLibrary } from "../data/context";
import {
  type Provider,
  providerReady,
  providerStatus,
  aiPhase,
} from "../lib/providers";
import { useNavigate } from "react-router-dom";
import { useRef } from "react";
import { folderPath } from "../lib/domain";
import { useNoteAnalysis } from "../lib/analysis";
import { aiErrorMessage } from "../lib/ai-errors";
export function ProviderChoice({
  onSelect,
  needsAgent,
}: {
  needsAgent?: boolean;
  onSelect?: (p: Provider | undefined) => void;
}) {
  const [items, setItems] = useState<Provider[]>([]),
    [value, setValue] = useState(
      () => localStorage.getItem("gulunote.provider") || "",
    ),
    [error, setError] = useState("");
  const latest = useRef(onSelect);
  latest.current = onSelect;
  const navigate = useNavigate();
  const load = async () => {
    try {
      const r = await api<{ items: Provider[] }>("/providers");
      setItems(r.items);
      setError("");
      const saved = localStorage.getItem("gulunote.provider");
      const chosen =
        r.items.find((p) => p.id === saved) ||
        r.items.find((p) => providerReady(p, needsAgent));
      if (chosen) {
        setValue(chosen.id);
        localStorage.setItem("gulunote.provider", chosen.id);
      } else {
        setValue("");
        localStorage.removeItem("gulunote.provider");
      }
      latest.current?.(chosen);
    } catch (e) {
      setError((e as Error).message);
      latest.current?.(undefined);
    }
  };
  useEffect(() => {
    void load();
    window.addEventListener("gulunote:providers", load);
    return () => window.removeEventListener("gulunote:providers", load);
  }, [needsAgent]);
  return (
    <div className="provider-choice">
      <ErrorMessage message={error} retry={() => void load()} />
      <select
        className="secondary"
        aria-label="服务商与模型"
        value={value}
        onChange={(e) => {
          setValue(e.target.value);
          localStorage.setItem("gulunote.provider", e.target.value);
          latest.current?.(items.find((p) => p.id === e.target.value));
        }}
      >
        <option value="">选择 AI 服务</option>
        {items.map((p) => (
          <option value={p.id} key={p.id}>
            {p.display_name} · {p.model || "未选模型"} ·{" "}
            {providerStatus(p, needsAgent)}
          </option>
        ))}
      </select>
      <button className="text-button" onClick={() => navigate("/settings/ai")}>
        {items.length ? "管理 AI 服务" : "连接 AI"}
      </button>
    </div>
  );
}
export function ServerAnalysis({
  note,
  onClose,
}: {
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
  const [clock, setClock] = useState(Date.now());
  const { data, reload, notify } = useLibrary();
  const navigate = useNavigate();
  const busy = submitting || !!active;
  const ready = providerReady(provider, mode === "agent");
  const output = result?.result_json;
  const applied = result?.analysis.state === "applied";
  const stale =
    !!result && result.analysis.source_revision !== String(note.revision);
  const changedTags = selectedTags.filter((t) => !note.tags.includes(t));
  const hasChanges = !!folder || changedTags.length > 0;
  useEffect(() => {
    setFolder("");
    setSelectedTags([]);
  }, [result?.id]);
  useEffect(() => {
    if (!active) return;
    const timer = setInterval(() => setClock(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [active?.id]);
  const parentPath = (id: string) =>
    output?.folder_context?.find((f) => f.folder_id === id)?.path.join(" / ") ||
    folderPath(data!.folders, id, note.section);
  const start = async () => {
    if (!provider || busy) return;
    setSubmitting(true);
    setError("");
    const key = `gulunote.analysis.${note.id}.${note.revision}.${provider.id}.${mode}`;
    const operation = sessionStorage.getItem(key) || uid();
    sessionStorage.setItem(key, operation);
    try {
      await write("/ai/analyses", {
        operation_id: operation,
        note_id: note.id,
        source_revision: String(note.revision),
        provider_id: provider.id,
        mode,
      });
      sessionStorage.removeItem(key);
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
      await write(`/ai/analyses/${result.id}/apply`, {
        source_revision: result.analysis.source_revision,
        tree_revision: result.analysis.tree_revision,
        content_hash: result.analysis.content_hash,
        tag_names: changedTags,
        ...(folder.startsWith("new:")
          ? {
              new_folder_proposal:
                output.new_folder_proposals![Number(folder.slice(4))],
            }
          : folder
            ? { folder_id: folder }
            : {}),
      });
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
    <Modal side title="分析当前笔记" onClose={onClose}>
      <p>分析已保存的标题和正文，摘要独立保存。</p>
      <ProviderChoice onSelect={setProvider} needsAgent={mode === "agent"} />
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
              已读取 {active.progress_current || 0} / {active.progress_total} 段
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
            <p role="status">所选整理建议已应用。</p>
          ) : (
            stale && (
              <p role="alert">正文或笔记位置已更新，重新分析后再应用建议。</p>
            )
          )}
          <h3>摘要</h3>
          <p>{output.summary}</p>
          <p className="inline-note">
            关键词：{output.keywords.join("、") || "无"}
          </p>
          <h3>建议位置</h3>
          <select
            className="form-input"
            aria-label="目录建议（确认后才移动）"
            disabled={applied || busy || stale}
            value={folder}
            onChange={(e) => setFolder(e.target.value)}
          >
            <option value="">保持当前目录</option>
            {output.folder_candidates.map((f) => (
              <option key={f.folder_id} value={f.folder_id}>
                {parentPath(f.folder_id)} · {f.reason}
              </option>
            ))}
            {(output.new_folder_proposals || []).map((p, i) => (
              <option key={i} value={`new:${i}`}>
                新建 {parentPath(p.parent_id)} / {p.segments.join(" / ")} ·{" "}
                {p.reason}
              </option>
            ))}
          </select>
          <h3>标签建议</h3>
          {!output.tag_suggestions.length && (
            <p className="inline-note">没有标签建议。</p>
          )}
          {output.tag_suggestions.map((tag) => (
            <label className="checkline" key={tag}>
              <input
                type="checkbox"
                disabled={applied || busy || stale || note.tags.includes(tag)}
                checked={note.tags.includes(tag) || selectedTags.includes(tag)}
                onChange={(e) =>
                  setSelectedTags(
                    e.target.checked
                      ? [...selectedTags, tag]
                      : selectedTags.filter((t) => t !== tag),
                  )
                }
              />
              {tag}
              {note.tags.includes(tag) && "（已有）"}
            </label>
          ))}
          <button
            className="primary"
            disabled={busy || applied || stale || !hasChanges}
            onClick={() => void apply()}
          >
            确认应用所选目录与标签
            {hasChanges
              ? `（${Number(!!folder)} 个位置、${changedTags.length} 个标签）`
              : ""}
          </button>
        </div>
      )}
    </Modal>
  );
}

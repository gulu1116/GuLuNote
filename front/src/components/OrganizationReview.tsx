import { useState } from "react";
import { Link } from "react-router-dom";
import { useLibrary } from "../data/context";
import { type OrganizationItem, organizationState } from "../data/organization";
import { write } from "../data/session";
import {
  useOrganizationChecks,
  useOrganizationNotes,
} from "../hooks/organization";
import {
  savedSelection,
  suggestedSelection,
} from "../hooks/analysis-selection";
import {
  type AnalysisSelection,
  type Suggestion,
  applySuggestions,
} from "../lib/analysis";
import { aiErrorMessage } from "../lib/ai-errors";
import { aiPhase } from "../lib/providers";
import { AnalysisOptions, analysisDestination } from "./AnalysisOptions";
import { ErrorMessage } from "./Primitives";

const labels = {
  all: "全部",
  ready: "待确认",
  running: "处理中",
  retry: "需处理",
  applied: "已应用",
};
type Filter = keyof typeof labels;

export function OrganizationReview({
  items,
  enabled,
  canRetry,
  retry,
  refresh,
}: {
  items: OrganizationItem[];
  enabled: boolean;
  canRetry: boolean;
  retry: (ids: string[]) => void;
  refresh: () => void;
}) {
  const { data, reload } = useLibrary();
  const { notes, error: headerError } = useOrganizationNotes(
    items.map((i) => i.note_id),
  );
  const [choices, setChoices] = useState<Record<string, AnalysisSelection>>({});
  const { isChecked, check, clear, hasChanges } = useOrganizationChecks(false);
  const [opened, setOpened] = useState<Set<string>>(() => new Set());
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [filter, setFilter] = useState<Filter>("all");
  const [search, setSearch] = useState("");
  const [busy, setBusy] = useState("");
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  if (!items.length) return null;
  const single = items.length === 1;
  const query = search.trim().toLowerCase();
  const counts = {
    all: items.length,
    ready: 0,
    running: 0,
    retry: 0,
    applied: 0,
  };
  const eligible: string[] = [];
  const waiting: string[] = [];
  const pending: (Suggestion & { id: string })[] = [];
  let hasVisible = false;
  const rows = items.map((item) => {
    const { request_id: id, result } = item;
    const note = notes.get(item.note_id);
    const choice =
      choices[id] ??
      (item.draft
        ? savedSelection(item.draft.selection)
        : suggestedSelection(result, single ? undefined : note?.tags));
    const actual = organizationState(item);
    const ready = actual === "ready";
    const state: Filter = errors[id] && ready ? "retry" : actual;
    counts[state]++;
    const available =
      ready &&
      note &&
      ((choice.folder && choice.folder !== note.folderId) ||
        choice.tags.some((t) => !note.tags.includes(t)));
    const visible =
      (filter === "all" || state === filter) &&
      item.title.toLowerCase().includes(query);
    if (state === "running") waiting.push(id);
    if (visible) {
      hasVisible = true;
      if (available) eligible.push(id);
    }
    const checked = !!available && (single || isChecked(id));
    if (checked) pending.push({ id, result, ...choice });
    const destination =
      ready && note && result.result_json && choice.folder
        ? analysisDestination(
            result.result_json,
            choice,
            data!.folders,
            note.section,
          ).target
        : "";
    const status =
      state === "running"
        ? aiPhase(result.phase)
        : state === "ready"
          ? "建议已生成"
          : labels[state];
    return (
      <article key={id} className="organization-item" hidden={!visible}>
        {!single && ready && (
          <label className="organization-check">
            <input
              type="checkbox"
              aria-label={"选择建议 " + item.title}
              disabled={!!busy || !available}
              checked={checked}
              onChange={(e) => check([id], e.target.checked)}
            />
          </label>
        )}
        <details
          open={single || !!errors[id]}
          onToggle={(e) => {
            if (e.currentTarget.open && !opened.has(id))
              setOpened((old) => new Set(old).add(id));
          }}
        >
          <summary>
            <strong>{item.title}</strong>
            <span data-state={state}>{status}</span>
            {!single && ready && (
              <small>
                {[destination, ...choice.tags.map((t) => "#" + t)]
                  .filter(Boolean)
                  .join(" · ") || "展开选择目录和标签"}
              </small>
            )}
          </summary>
          <Link className="text-button" to={"/notes/" + item.note_id}>
            查看原笔记
          </Link>
          <ErrorMessage message={errors[id]} />
          {ready && !note && (
            <p className="inline-note">
              暂时无法读取这篇笔记，请打开原笔记核对。
            </p>
          )}
          {ready && note && (single || opened.has(id)) && (
            <AnalysisOptions
              note={note}
              value={choice}
              result={result}
              draft={
                item.draft === null
                  ? { revision: "0", selection: choice }
                  : item.draft
              }
              disabled={!!busy}
              onChange={(value) =>
                setChoices((old) => ({ ...old, [id]: value }))
              }
            />
          )}
          {state === "retry" && (
            <>
              {!errors[id] && (
                <p className="inline-note">
                  {result.analysis?.state === "reverted"
                    ? "已撤销，需要重新分析"
                    : aiErrorMessage(result.error || result.state)}
                </p>
              )}
              <button
                className="secondary"
                disabled={!!busy || !canRetry}
                onClick={() => retry([item.note_id])}
              >
                重新分析这篇
              </button>
            </>
          )}
        </details>
      </article>
    );
  });
  const allChecked = !!eligible.length && eligible.every(isChecked);
  async function execute(stop: boolean) {
    const ids = stop ? waiting : pending.map((r) => r.id);
    if (busy || !ids.length) return;
    setError("");
    setMessage("");
    let succeeded = 0;
    const failures: Record<string, string> = {};
    try {
      if (stop) {
        for (const [index, id] of ids.entries()) {
          setBusy(`正在停止 · ${index + 1} / ${ids.length}`);
          try {
            await write("/ai/requests/" + id + "/cancel");
            succeeded++;
          } catch (e) {
            failures[id] = (e as Error).message;
          }
        }
      } else {
        setBusy(`正在应用 ${ids.length} 篇建议…`);
        const result = await applySuggestions(pending);
        for (const id of ids) {
          const status = result.items[id];
          if (status?.applied) succeeded++;
          else
            failures[id] = aiErrorMessage(
              status?.error || "请重新核对原笔记和目录。",
            );
        }
      }
      setErrors((old) => {
        const next = { ...old, ...failures };
        for (const id of ids) if (!(id in failures)) delete next[id];
        return next;
      });
      check(ids, false);
      const failed = ids.length - succeeded;
      setMessage(
        `${stop ? "已请求停止" : "已应用"} ${succeeded} 篇。` +
          (failed ? `另有 ${failed} 篇需核对。` : ""),
      );
      if (!stop) await reload();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      refresh();
      setBusy("");
    }
  }
  const completed = items.length - waiting.length;
  return (
    <>
      <section className="organize-progress">
        <div className="organize-tools">
          <strong role="status">
            {waiting.length ? "分析中" : "分析结束"} · {completed} /{" "}
            {items.length} 篇
          </strong>
          {!!waiting.length && (
            <button
              className="text-button"
              disabled={!!busy}
              onClick={() => void execute(true)}
            >
              停止本批分析
            </button>
          )}
        </div>
        <progress aria-label="分析进度" value={completed} max={items.length} />
      </section>
      {!single && (
        <>
          <div
            className="organize-filter"
            role="group"
            aria-label="按整理状态筛选"
          >
            {(Object.keys(labels) as Filter[]).map((key) => (
              <button
                key={key}
                className="text-button"
                aria-pressed={filter === key}
                onClick={() => setFilter(key)}
              >
                {labels[key]} {counts[key]}
              </button>
            ))}
          </div>
          <div className="organize-tools">
            <input
              type="search"
              className="form-input"
              placeholder="搜索笔记标题"
              aria-label="搜索整理结果"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
            <button
              className="text-button"
              disabled={!!busy || !eligible.length}
              onClick={() => check(eligible, !allChecked)}
            >
              {allChecked ? "取消选择当前建议" : "选择当前可用建议"}
            </button>
          </div>
        </>
      )}
      <ErrorMessage message={error || headerError} />
      {message && <p role="status">{message}</p>}
      {!hasVisible && <p className="inline-note">没有符合条件的笔记。</p>}
      {rows}
      {(!!pending.length || hasChanges) && (
        <div className="organize-actions">
          {!single && (
            <button className="text-button" disabled={!!busy} onClick={clear}>
              清空选择
            </button>
          )}
          <button
            className="primary"
            disabled={!!busy || !enabled || !pending.length}
            onClick={() => void execute(false)}
          >
            {busy ||
              (pending.length
                ? `应用选中的 ${pending.length} 篇建议`
                : "暂无可应用的建议")}
          </button>
        </div>
      )}
    </>
  );
}

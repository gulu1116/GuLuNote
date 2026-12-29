import { useState } from "react";
import { Link } from "react-router-dom";
import { useLibrary } from "../data/context";
import { type OrganizationItem, organizationState } from "../data/organization";
import { write } from "../data/session";
import { useOrganizationNotes } from "../hooks/organization";
import {
  savedSelection,
  suggestedSelection,
  type AnalysisSelection,
} from "../hooks/analysis-selection";
import { applySuggestions } from "../lib/analysis";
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
  const [checked, setChecked] = useState<Set<string>>(() => new Set());
  const [opened, setOpened] = useState<Set<string>>(() => new Set());
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [filter, setFilter] = useState<Filter>("all");
  const [search, setSearch] = useState("");
  const [busy, setBusy] = useState("");
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const single = items.length === 1;
  const rows = items.map((item) => {
    const { request_id: id, result } = item;
    const note = notes.get(item.note_id);
    const proposed = suggestedSelection(result);
    if (!single && note)
      proposed.tags =
        result.result_json?.tag_suggestions.filter(
          (t) => !note.tags.includes(t),
        ) ?? [];
    const choice =
      choices[id] ??
      (item.draft ? savedSelection(item.draft.selection) : proposed);
    const actual = organizationState(item);
    const state: Filter = errors[id] && actual === "ready" ? "retry" : actual;
    const available =
      actual === "ready" &&
      note &&
      ((choice.folder && choice.folder !== note.folderId) ||
        choice.tags.some((t) => !note.tags.includes(t)));
    const visible =
      (filter === "all" || state === filter) &&
      item.title.toLowerCase().includes(search.trim().toLowerCase());
    return { item, id, state, note, choice, available, visible };
  });
  const visible = rows.filter((row) => row.visible);
  const eligible = visible.filter((r) => r.available);
  const waiting = rows.filter((r) => r.state === "running");
  const allChecked =
    !!eligible.length && eligible.every((r) => checked.has(r.id));
  const pending = rows.filter(
    (r) => r.available && (single || checked.has(r.id)),
  );
  function check(ids: string[], on: boolean) {
    setChecked((old) => {
      const next = new Set(old);
      for (const id of ids)
        if (on) next.add(id);
        else next.delete(id);
      return next;
    });
  }
  async function execute(stop: boolean) {
    const targets = stop ? waiting : pending;
    if (busy || !targets.length) return;
    setError("");
    setMessage("");
    let succeeded = 0;
    const failures: Record<string, string> = {};
    try {
      if (stop) {
        for (const [index, { id }] of targets.entries()) {
          setBusy(`正在停止 · ${index + 1} / ${targets.length}`);
          try {
            await write("/ai/requests/" + id + "/cancel");
            succeeded++;
          } catch (e) {
            failures[id] = (e as Error).message;
          }
        }
      } else {
        setBusy(`正在应用 ${targets.length} 篇建议…`);
        const result = await applySuggestions(
          targets.map(({ item, choice }) => ({
            result: item.result,
            ...choice,
          })),
        );
        for (const { id } of targets) {
          const status = result.items[id];
          if (status?.applied) succeeded++;
          else
            failures[id] = aiErrorMessage(
              status?.error || "请重新核对原笔记和目录。",
            );
        }
      }
      setErrors((old) => {
        const next = { ...old };
        for (const { id } of targets) delete next[id];
        return { ...next, ...failures };
      });
      check(
        targets.map((t) => t.id),
        false,
      );
      const failed = targets.length - succeeded;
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
  if (!items.length) return null;
  return (
    <>
      <section className="organize-progress">
        <div className="organize-tools">
          <strong role="status">
            {waiting.length ? "分析中" : "分析结束"} ·{" "}
            {items.length - waiting.length} / {items.length} 篇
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
        <progress
          aria-label="分析进度"
          value={items.length - waiting.length}
          max={items.length}
        />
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
                {labels[key]}{" "}
                {key === "all"
                  ? rows.length
                  : rows.filter((r) => r.state === key).length}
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
              onClick={() =>
                check(
                  eligible.map((r) => r.id),
                  !allChecked,
                )
              }
            >
              {allChecked ? "取消选择当前建议" : "选择当前可用建议"}
            </button>
          </div>
        </>
      )}
      <ErrorMessage message={error || headerError} />
      {message && <p role="status">{message}</p>}
      {!visible.length && <p className="inline-note">没有符合条件的笔记。</p>}
      {rows.map((row) => {
        const { item, id, note, state, choice } = row;
        const { result } = item;
        const ready = organizationState(item) === "ready";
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
          <article key={id} className="organization-item" hidden={!row.visible}>
            {!single && ready && (
              <label className="organization-check">
                <input
                  type="checkbox"
                  aria-label={"选择建议 " + item.title}
                  disabled={!!busy || !row.available}
                  checked={!!row.available && checked.has(id)}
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
      })}
      {(!!pending.length || !!checked.size) && (
        <div className="organize-actions">
          {!single && (
            <button
              className="text-button"
              disabled={!!busy}
              onClick={() => setChecked(new Set())}
            >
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

import { secondaryButton } from "./buttons";
import { checkbox, toggleOption } from "./options";
import { useEffect, useLayoutEffect, useMemo, useState, useSyncExternalStore } from "react";
import { useSubmission } from "../hooks/submission";
import { api, recoveryScope, subscribeSession, write } from "../data/session";
import { type Asset } from "../data/types";
import { aiErrorMessage } from "../lib/ai-errors";
import { ErrorMessage } from "./Primitives";
import { useLibrary } from "../data/context";
import { taskLinks } from "../data/tasks";

type Selection = {
  selected: string[];
  onChange: (ids: string[]) => void;
};

function sourceCheckbox(
  id: string,
  { selected, onChange }: Selection,
  locked = false,
) {
  const checked = selected.includes(id);
  return checkbox(
    checked,
    (on) => onChange(toggleOption(selected, id, on)),
    locked || (!checked && selected.length >= 4),
  );
}

export function TaskSourcesPicker({
  notes,
  disabled,
  ...choice
}: Selection & { notes?: ReadonlySet<string>; disabled?: boolean }) {
  const { data } = useLibrary();
  const choices = notes
    ? data!.tasks.filter((t) =>
        taskLinks(t).some((l) => !l.is_broken && notes.has(l.note_id)),
      )
    : data!.tasks;
  return (
    <fieldset disabled={disabled}>
      <legend>逐项选择待办（最多四项）</legend>
      {choices.map((t) => (
        <label key={t.id} className="checkline">
          {sourceCheckbox(t.id, choice)}
          {t.title} · {t.id}
        </label>
      ))}
      {!choices.length && <p>当前已加载范围没有可选待办。</p>}
      {choice.selected
        .filter((id) => !choices.some((t) => t.id === id))
        .map((id) => (
          <button
            key={id}
            onClick={() =>
              choice.onChange(choice.selected.filter((i) => i !== id))
            }
          >
            移除未载入的待办 {id}
          </button>
        ))}
    </fieldset>
  );
}

const processing = new Set(["pending", "running", "retry_wait"]);

type Document = {
  asset_id: string;
  state: string;
  error?: string;
  coverage: {
    processed_pages?: number;
    total_pages?: number;
    partial?: boolean;
    empty_pages?: number[];
  };
};
export function PdfSources({
  assets,
  disabled,
  ...choice
}: Selection & { assets: Asset[]; disabled: boolean }) {
  const pdfs = useMemo(() => {
    const first: Asset[] = [];
    for (const asset of assets) {
      if (asset.name.toLowerCase().endsWith(".pdf")) first.push(asset);
      if (first.length === 50) break;
    }
    return first;
  }, [assets]);
  const key = pdfs.map((a) => a.id).join(",");
  const [items, setItems] = useState<Document[]>([]);
  const { busy, active: reading, error, setError, submit } = useSubmission();
  const polling = items.some((d) => processing.has(d.state));
  const access = useSyncExternalStore(subscribeSession, recoveryScope, recoveryScope);
  const scope = useMemo(
    () => ({ key, access, active: false, issued: 0, shown: 0 }),
    [key, access],
  );
  useLayoutEffect(() => {
    setItems((old) => (old.length ? [] : old));
  }, [access]);
  useLayoutEffect(() => {
    scope.active = true;
    setError("");
    return () => {
      scope.active = false;
    };
  }, [scope]);
  const current = () => scope.active && scope.access === recoveryScope();
  const refresh = async (active?: () => boolean) => {
    if (!current()) return;
    const request = ++scope.issued;
    let next: Document[] | undefined;
    let message = "";
    try {
      next = (await api(`/ai/documents?asset_ids=${scope.key}`)).items;
    } catch (e) {
      message = (e as Error).message;
    }
    if (!current() || (active && !active()) || request <= scope.shown) return;
    scope.shown = request;
    if (next) setItems(next);
    else setError(message);
  };
  useEffect(() => {
    if (!key) {
      setItems([]);
      return;
    }
    let active = true;
    const load = () => refresh(() => active);
    void load();
    const timer = polling || reading ? setInterval(load, 2000) : undefined;
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, [scope, polling, reading]);
  if (!pdfs.length) return null;
  return (
    <details className="pdf-sources">
      <summary>
        选择 PDF 附件
        {choice.selected.length ? ` · 已选 ${choice.selected.length} 份` : ""}
      </summary>
      <p className="inline-note">
        先在本机读取文字，再勾选要发送给模型的附件（最多 4
        份）。请明确指定页码，合计最多四页。扫描件暂不识别文字。这里显示当前范围内最多
        50 份 PDF。
      </p>
      <ErrorMessage message={error} />
      {pdfs.map((a) => {
        const doc = items.find((d) => d.asset_id === a.id);
        const ready = doc?.state === "ready";
        const waiting = processing.has(doc?.state || "");
        return (
          <div className="ai-action-card" key={a.id}>
            <label className="checkline">
              {sourceCheckbox(a.id, choice, disabled || !ready)}
              {a.name}
            </label>
            {ready ? (
              <p className="inline-note">
                本机已处理 {doc.coverage.processed_pages} /{" "}
                {doc.coverage.total_pages} 页
                {doc.coverage.partial ? "，部分页面或文字未读取完整" : ""}
                {doc.coverage.empty_pages?.length
                  ? `，${doc.coverage.empty_pages.length} 页未提取到文字`
                  : ""}
                。仅选取指定页的片段。
              </p>
            ) : (
              secondaryButton(
                waiting || reading === a.id
                  ? "正在读取文字"
                  : "在本机读取 PDF 文字",
                () => {
                  if (!current()) return;
                  return submit({
                    key: a.id,
                    async run() {
                      try {
                        await write(`/assets/${a.id}/ai-text`);
                        await refresh();
                      } catch (e) {
                        if (current()) setError((e as Error).message);
                      }
                    },
                  });
                },
                disabled || busy || waiting,
              )
            )}
            {doc?.error && <p role="alert">{aiErrorMessage(doc.error)}</p>}
          </div>
        );
      })}
    </details>
  );
}

import { useEffect, useMemo, useState } from "react";
import { api, write } from "../data/session";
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
  return (
    <input
      type="checkbox"
      checked={checked}
      disabled={locked || (!checked && selected.length >= 4)}
      onChange={(e) =>
        onChange(
          e.target.checked
            ? [...selected, id]
            : selected.filter((i) => i !== id),
        )
      }
    />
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
  const read = () => api(`/ai/documents?asset_ids=${key}`);
  const [items, setItems] = useState<Document[]>([]),
    [error, setError] = useState(""),
    [busy, setBusy] = useState("");
  const polling = items.some((d) => processing.has(d.state));
  useEffect(() => {
    if (!key) {
      setItems([]);
      return;
    }
    let active = true;
    const load = () =>
      read()
        .then((r) => {
          if (active) setItems(r.items);
        })
        .catch((e) => {
          if (active) setError(e.message);
        });
    void load();
    const timer = polling || busy ? setInterval(load, 2000) : undefined;
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, [key, polling, busy]);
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
              <button
                className="secondary"
                disabled={disabled || !!busy || waiting}
                onClick={async () => {
                  setBusy(a.id);
                  setError("");
                  try {
                    await write(`/assets/${a.id}/ai-text`);
                    const r = await read();
                    setItems(r.items);
                  } catch (e) {
                    setError((e as Error).message);
                  } finally {
                    setBusy("");
                  }
                }}
              >
                {waiting || busy === a.id
                  ? "正在读取文字"
                  : "在本机读取 PDF 文字"}
              </button>
            )}
            {doc?.error && <p role="alert">{aiErrorMessage(doc.error)}</p>}
          </div>
        );
      })}
    </details>
  );
}

import { useEffect, useState } from "react";
import { api, write } from "../data/session";
import { type Asset } from "../data/types";
import { aiErrorMessage } from "../lib/ai-errors";
import { ErrorMessage } from "./Primitives";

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
  selected,
  disabled,
  onChange,
}: {
  assets: Asset[];
  selected: string[];
  disabled: boolean;
  onChange: (ids: string[]) => void;
}) {
  const pdfs = assets
    .filter((a) => a.name.toLowerCase().endsWith(".pdf"))
    .slice(0, 50);
  const key = pdfs.map((a) => a.id).join(",");
  const [items, setItems] = useState<Document[]>([]),
    [error, setError] = useState(""),
    [busy, setBusy] = useState("");
  const polling = items.some((d) =>
    ["pending", "running", "retry_wait"].includes(d.state),
  );
  useEffect(() => {
    if (!key) {
      setItems([]);
      return;
    }
    let active = true;
    const load = () =>
      api(`/ai/documents?asset_ids=${key}`)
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
        选择 PDF 附件{selected.length ? ` · 已选 ${selected.length} 份` : ""}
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
        const waiting = ["pending", "running", "retry_wait"].includes(
          doc?.state || "",
        );
        return (
          <div className="ai-action-card" key={a.id}>
            <label className="checkline">
              <input
                type="checkbox"
                checked={selected.includes(a.id)}
                disabled={
                  disabled ||
                  !ready ||
                  (!selected.includes(a.id) && selected.length >= 4)
                }
                onChange={(e) =>
                  onChange(
                    e.target.checked
                      ? [...selected, a.id]
                      : selected.filter((id) => id !== a.id),
                  )
                }
              />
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
                    const r = await api(`/ai/documents?asset_ids=${key}`);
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

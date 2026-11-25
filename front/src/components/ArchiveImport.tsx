import { useEffect, useState } from "react";
import { useLibrary } from "../data/context";
import { write, writeRecoverable } from "../data/server";
import { ErrorMessage } from "./Primitives";
export function ArchiveImport({
  target,
  onBusy,
}: {
  target: string;
  onBusy: (value: boolean) => void;
}) {
  const { reload, notify } = useLibrary();
  const [policy, setPolicy] = useState("rename"),
    [preview, setPreview] = useState<{
      transfer_id: string;
      preview_token: string;
      notes: Array<{ title: string; path: string }>;
    }>();
  const [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  useEffect(() => {
    onBusy(busy);
  }, [busy, onBusy]);
  return (
    <div className="file-row">
      <h3>导入便携笔记包</h3>
      <ErrorMessage message={error} />
      <label>
        同名笔记
        <select
          className="form-input"
          value={policy}
          disabled={busy}
          onChange={(e) => setPolicy(e.target.value)}
        >
          <option value="rename">重命名导入</option>
          <option value="skip">跳过并保留已有笔记链接</option>
        </select>
      </label>
      <input
        type="file"
        aria-label="选择便携笔记包"
        accept=".zip"
        disabled={busy}
        onChange={(e) => {
          const file = e.target.files?.[0];
          e.target.value = "";
          if (!file) return;
          setBusy(true);
          setError("");
          setPreview(undefined);
          void (async () => {
            if (file.size > 64 * 1024 * 1024)
              throw Error("便携笔记包不能超过64MiB");
            const encoded = await new Promise<string>((resolve, reject) => {
              const reader = new FileReader();
              reader.onload = () =>
                resolve(String(reader.result).split(",")[1]);
              reader.onerror = () => reject(Error("文件读取失败"));
              reader.readAsDataURL(file);
            });
            setPreview(
              await write("/imports/prepare", {
                archive_base64: encoded,
                target_folder_id: target || null,
              }),
            );
          })()
            .catch((e) => setError(e.message))
            .finally(() => setBusy(false));
        }}
      />
      {preview && (
        <>
          <p>预检通过：{preview.notes.length} 篇笔记</p>
          {preview.notes.slice(0, 50).map((n) => (
            <p key={n.path}>
              {n.title} · {n.path}
            </p>
          ))}
          <button
            disabled={busy}
            onClick={() => {
              setBusy(true);
              setError("");
              void writeRecoverable(
                `/imports/${preview.transfer_id}/commit`,
                {
                  preview_token: preview.preview_token,
                  conflict_policy: policy,
                },
                preview.transfer_id,
              )
                .then(async (r) => {
                  setPreview(undefined);
                  await reload();
                  notify(
                    `已导入 ${r.imported.length} 篇，跳过 ${r.skipped.length} 篇`,
                  );
                })
                .catch((e) => setError(e.message))
                .finally(() => setBusy(false));
            }}
          >
            确认导入
          </button>
          <button disabled={busy} onClick={() => setPreview(undefined)}>
            取消
          </button>
        </>
      )}
      {busy && <p role="status">正在处理导入…</p>}
    </div>
  );
}

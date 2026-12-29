import { useEffect, useState } from "react";
import { useLibrary } from "../data/context";
import { write } from "../data/session";
import { writeRecoverable } from "../data/requests";
import { ErrorMessage } from "./Primitives";
export function ArchiveImport({
  target,
  onBusy,
}: {
  target: string;
  onBusy: (value: boolean) => void;
}) {
  const { reload, notify } = useLibrary();
  const [projectMode, setMode] = useState("notes");
  const [policy, setPolicy] = useState("rename"),
    [preview, setPreview] = useState<{
      project?: {
        title: string;
        tasks: number;
        can_update: boolean;
        description: string;
        next_step: string;
      };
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
          setMode("notes");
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
          <p>已核对 {preview.notes.length} 篇笔记</p>
          {preview.project && (
            <>
              <label>
                项目 · {preview.project.title}
                <select
                  className="form-input"
                  disabled={busy}
                  value={projectMode}
                  onChange={(e) => setMode(e.target.value)}
                >
                  <option value="notes">仅导入笔记</option>
                  <option value="copy">
                    新建项目副本及 {preview.project.tasks} 项任务
                  </option>
                  {preview.project.can_update && (
                    <option value="update">
                      仅更新原项目的标题、说明和下一步
                    </option>
                  )}
                </select>
              </label>
              {projectMode === "copy" && (
                <p>
                  同名笔记将重命名。已完成任务转为待处理，不复制排期、提醒和历史。
                </p>
              )}
              {projectMode === "update" && (
                <p>
                  将覆盖项目说明和下一步，保留已有成员。
                  <br />
                  说明 · {preview.project.description || "空"}
                  <br />
                  下一步 · {preview.project.next_step || "空"}
                </p>
              )}
              {projectMode === "notes" && !preview.notes.length && (
                <p>此包没有笔记，请选择项目导入方式。</p>
              )}
            </>
          )}
          {preview.notes.slice(0, 50).map((n) => (
            <p key={n.path}>
              {n.title} · {n.path}
            </p>
          ))}
          <button
            disabled={
              busy || (!preview.notes.length && projectMode === "notes")
            }
            onClick={() => {
              setBusy(true);
              setError("");
              void writeRecoverable(
                `/imports/${preview.transfer_id}/commit`,
                {
                  preview_token: preview.preview_token,
                  conflict_policy: projectMode === "copy" ? "rename" : policy,
                  project_mode: projectMode,
                },
                preview.transfer_id,
              )
                .then(async (r) => {
                  setPreview(undefined);
                  await reload();
                  notify(
                    r.project_id
                      ? "项目已保存，可在项目与领域中打开"
                      : `已导入 ${r.imported.length} 篇，跳过 ${r.skipped.length} 篇`,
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

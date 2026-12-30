import { fixedSelect } from "./options";
import { useSubmission } from "../hooks/submission";
import { discard } from "../lib/confirm";
import { savePendingEditors } from "../data/pending-editor";
import { useEffect, useRef, useState } from "react";
import { api, write } from "../data/session";
import { exportServer } from "../data/jobs";
import { demoMode } from "../data/repository";
import { type Section, uid } from "../data/types";
import { useLibrary } from "../data/context";
import { folderPath, newNote } from "../lib/domain";
import { Modal, ErrorMessage } from "./Primitives";
import { ArchiveImport } from "./ArchiveImport";
import { useBeforeUnload } from "../hooks/unsaved";
type PendingFile = {
  id: string;
  title: string;
  body: string;
  status: "pending" | "imported" | "skipped";
};
export function DirectoryTransfer({
  section,
  folderId,
  mode,
  onClose,
}: {
  section: Section;
  folderId: string | null;
  mode: "import" | "export";
  onClose: () => void;
}) {
  const { data, reload, notify, run } = useLibrary();
  const [target, setTarget] = useState("");
  const [files, setFiles] = useState<PendingFile[]>([]);
  const [kind, setKind] = useState("markdown"),
    [policy, setPolicy] = useState("rename");
  const { busy, setBusy, error, setError, submit } = useSubmission();
  const counts = { imported: 0, skipped: 0, pending: 0 };
  for (const file of files) counts[file.status]++;
  const pending = counts.pending > 0;
  const running = useRef(false);
  useBeforeUnload(busy || pending);
  useEffect(() => {
    if (demoMode) {
      setTarget(folderId || "root");
      return;
    }
    let active = true;
    void api("/sections")
      .then((r) => {
        if (active)
          setTarget(
            folderId ||
              r.items.find((s: { code: string }) => s.code === section)
                ?.root_folder_id ||
              "",
          );
      })
      .catch((e) => setError(e.message));
    return () => {
      active = false;
    };
  }, [folderId, section]);
  const close = async () => {
    if (
      !busy &&
      (!pending ||
        (await discard("还有未导入的文件，关闭并放弃本次选择？", "放弃选择")))
    )
      onClose();
  };
  const importFiles = async () => {
    if (running.current) return;
    running.current = true;
    setBusy(true);
    setError("");
    const next = [...files];
    try {
      for (let i = 0; i < next.length; i++) {
        const f = next[i];
        if (f.status !== "pending") continue;
        let skipped = false;
        if (demoMode) {
          const duplicate = data!.notes.some(
            (n) =>
              n.title === f.title &&
              n.section === section &&
              n.folderId === folderId,
          );
          skipped = duplicate && policy === "skip";
          if (!skipped)
            await run({
              type: "note.create",
              note: newNote(f.id, section, folderId, {
                title: duplicate ? f.title + "（导入）" : f.title,
                body: f.body,
              }),
            });
        } else {
          const result = await write("/imports/markdown", {
            operation_id: f.id,
            title: f.title,
            markdown: f.body,
            target_folder_id: target,
            conflict_policy: policy,
          });
          skipped = !!result.skipped;
        }
        next[i] = { ...f, status: skipped ? "skipped" : "imported" };
        setFiles([...next]);
      }
      notify("导入完成");
    } catch (e) {
      setError((e as Error).message + "；已完成的文件已保留，可重试剩余文件。");
    } finally {
      await reload().catch((e) => setError(e.message));
      running.current = false;
      setBusy(false);
    }
  };
  return (
    <Modal
      title={mode === "import" ? "导入到此目录" : "导出此目录"}
      onClose={close}
    >
      <p className="transfer-target">
        目标目录：
        <strong>{folderPath(data!.folders, folderId, section)}</strong>
      </p>
      <ErrorMessage message={error} />
      {mode === "export" ? (
        <>
          <p>
            导出此目录及所有子目录中的笔记、附件和内部引用，保存为 ZIP 笔记包。
          </p>
          <button
            className="primary"
            disabled={busy || !target || demoMode}
            onClick={() =>
              submit(async () => {
                await savePendingEditors();
                await exportServer("folder_zip", target);
                notify("目录笔记包已生成");
                onClose();
              })
            }
          >
            {busy ? "正在生成笔记包…" : "导出目录 ZIP"}
          </button>
          {demoMode && <p>批量目录导出需要连接本机服务。</p>}
        </>
      ) : (
        <>
          {!demoMode && (
            <div className="segmented" aria-label="导入类型">
              <button
                className={kind === "markdown" ? "selected" : ""}
                disabled={busy || pending}
                onClick={() => setKind("markdown")}
              >
                Markdown 文件
              </button>
              <button
                className={kind === "archive" ? "selected" : ""}
                disabled={busy || pending}
                onClick={() => setKind("archive")}
              >
                GuLuNote 笔记包
              </button>
            </div>
          )}
          {kind === "archive" && target ? (
            <ArchiveImport target={target} onBusy={setBusy} />
          ) : (
            <>
              <p className="inline-note">
                支持一次选择多篇 .md / .markdown / .txt
                文件（UTF-8）。带附件的资料请使用 GuLuNote 笔记包。
              </p>
              <input
                type="file"
                multiple
                accept=".md,.markdown,.txt"
                aria-label="选择要导入的笔记"
                disabled={busy}
                onChange={(e) => {
                  const picked = Array.from(e.target.files || []);
                  e.target.value = "";
                  if (!picked.length) return;
                  return submit(async () => {
                    if (
                      picked.length > 100 ||
                      picked.reduce((n, f) => n + f.size, 0) > 20 * 1024 * 1024
                    )
                      throw Error("每批最多 100 篇、合计 20 MiB");
                    const decoded = await Promise.all(
                      picked.map(async (f) => {
                        const extension = /\.(md|markdown|txt)$/i.exec(f.name);
                        if (!extension)
                          throw Error("请选择 Markdown 或文本文件");
                        const body = new TextDecoder("utf-8", {
                          fatal: true,
                        }).decode(await f.arrayBuffer());
                        return {
                          id: uid(),
                          title: f.name.slice(0, Math.min(extension.index, 512)) || "未命名笔记",
                          body,
                          status: "pending" as const,
                        };
                      }),
                    );
                    setFiles(decoded);
                  });
                }}
              />
              {!!files.length && (
                <>
                  <label>
                    同名笔记
                    {fixedSelect(
                      {
                        rename: "保留原笔记，重命名导入",
                        skip: "跳过同名笔记",
                      },
                      policy,
                      setPolicy,
                      {
                        className: "form-input",
                        "aria-label": "同名笔记处理",
                        disabled: busy || counts.pending !== files.length,
                      },
                    )}
                  </label>
                  <ul className="transfer-preview">
                    {files.map((f) => (
                      <li key={f.id}>
                        <span>{f.title}</span>
                        <small>
                          {f.status === "imported"
                            ? "已导入"
                            : f.status === "skipped"
                              ? "已跳过"
                              : `${f.body.length} 字符 · 待导入`}
                        </small>
                      </li>
                    ))}
                  </ul>
                  <p role="status">
                    {counts.imported}{" "}
                    篇已导入，
                    {counts.skipped}{" "}
                    篇已跳过
                  </p>
                  {pending ? (
                    <button
                      className="primary"
                      disabled={busy || !target}
                      onClick={() => void importFiles()}
                    >
                      {busy ? "正在导入…" : "确认导入"}
                    </button>
                  ) : (
                    <button className="primary" onClick={onClose}>
                      完成
                    </button>
                  )}
                </>
              )}
            </>
          )}
        </>
      )}
    </Modal>
  );
}

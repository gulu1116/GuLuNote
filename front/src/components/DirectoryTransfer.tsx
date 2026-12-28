import { discard } from "../lib/confirm";
import { savePendingEditors } from "../data/pending-editor";
import { useEffect, useRef, useState } from "react";
import { api, exportFolderServer, write } from "../data/server";
import { demoMode } from "../data/repository";
import { type Section, uid } from "../data/types";
import { useLibrary } from "../data/context";
import { folderPath } from "../lib/domain";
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
  const [started, setStarted] = useState(false);
  const [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  const running = useRef(false);
  useBeforeUnload(busy || files.some((f) => f.status === "pending"));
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
      (!files.some((f) => f.status === "pending") ||
        (await discard("还有未导入的文件，关闭并放弃本次选择？", "放弃选择")))
    )
      onClose();
  };
  const importFiles = async () => {
    if (running.current) return;
    running.current = true;
    setStarted(true);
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
              note: {
                id: f.id,
                title: duplicate ? f.title + "（导入）" : f.title,
                body: f.body,
                section,
                folderId,
                tags: [],
                pinned: false,
                favorite: false,
                revision: 1,
                createdAt: new Date().toISOString(),
                updatedAt: new Date().toISOString(),
              },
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
            onClick={async () => {
              setBusy(true);
              setError("");
              try {
                await savePendingEditors();
                await exportFolderServer(target);
                notify("目录笔记包已生成");
                onClose();
              } catch (e) {
                setError((e as Error).message);
              } finally {
                setBusy(false);
              }
            }}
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
                disabled={busy || files.some((f) => f.status === "pending")}
                onClick={() => setKind("markdown")}
              >
                Markdown 文件
              </button>
              <button
                className={kind === "archive" ? "selected" : ""}
                disabled={busy || files.some((f) => f.status === "pending")}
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
                onChange={async (e) => {
                  const picked = Array.from(e.target.files || []);
                  e.target.value = "";
                  if (!picked.length) return;
                  setError("");
                  setBusy(true);
                  try {
                    if (
                      picked.length > 100 ||
                      picked.reduce((n, f) => n + f.size, 0) > 20 * 1024 * 1024
                    )
                      throw Error("每批最多 100 篇、合计 20 MiB");
                    const decoded = await Promise.all(
                      picked.map(async (f) => {
                        if (!/\.(md|markdown|txt)$/i.test(f.name))
                          throw Error("请选择 Markdown 或文本文件");
                        const body = new TextDecoder("utf-8", {
                          fatal: true,
                        }).decode(await f.arrayBuffer());
                        return {
                          id: uid(),
                          title:
                            f.name
                              .replace(/\.(md|markdown|txt)$/i, "")
                              .slice(0, 512) || "未命名笔记",
                          body,
                          status: "pending" as const,
                        };
                      }),
                    );
                    setFiles(decoded);
                    setStarted(false);
                  } catch (e) {
                    setError((e as Error).message);
                  } finally {
                    setBusy(false);
                  }
                }}
              />
              {!!files.length && (
                <>
                  <label>
                    同名笔记
                    <select
                      className="form-input"
                      aria-label="同名笔记处理"
                      value={policy}
                      disabled={
                        busy || files.some((f) => f.status !== "pending")
                      }
                      onChange={(e) => setPolicy(e.target.value)}
                    >
                      <option value="rename">保留原笔记，重命名导入</option>
                      <option value="skip">跳过同名笔记</option>
                    </select>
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
                    {files.filter((f) => f.status === "imported").length}{" "}
                    篇已导入，
                    {files.filter((f) => f.status === "skipped").length}{" "}
                    篇已跳过
                  </p>
                  {files.some((f) => f.status === "pending") ? (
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

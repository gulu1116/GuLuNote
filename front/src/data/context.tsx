import type { TaskCommand } from "./tasks";
import { discardDraft } from "./edit-session";
import { isNetworkError } from "../lib/network-errors";
import { discard, isCancelled } from "../lib/confirm";
import { savePendingEditor, savePendingEditors } from "./pending-editor";
import { synchronize } from "./server";
import { pending } from "./outbox";
import { exportLocalDrafts, listDrafts } from "./drafts";
import { Modal } from "../components/Primitives";
import { downloadBlob, safeName } from "../lib/export";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useState,
  useRef,
  type ReactNode,
} from "react";
import { type LibraryData } from "./types";
import { loadLibrary, execute, demoMode } from "./repository";
import { type Command } from "./commands";
type Context = {
  data: LibraryData | null;
  loading: boolean;
  error: string;
  disconnected: boolean;
  accessDenied: boolean;
  reload: () => Promise<void>;
  runTask: (c: TaskCommand) => Promise<LibraryData>;
  run: (c: Command) => Promise<void>;
  replace: (d: LibraryData) => void;
  notify: (s: string) => void;
  mode: "demo" | "api";
};
const LibraryContext = createContext<Context>(null!);
export function LibraryProvider({ children }: { children: ReactNode }) {
  const [data, setData] = useState<LibraryData | null>(null),
    [loading, setLoading] = useState(true),
    [problem, setProblem] = useState<Error | null>(null),
    [toast, setToast] = useState("");
  const generation = useRef(0);
  const mutations = useRef(0);
  const reload = useCallback(async () => {
    const version = ++generation.current;
    setLoading(true);
    try {
      const next = await loadLibrary();
      if (version === generation.current) {
        setData(next);
        setProblem(null);
      }
    } catch (e) {
      if (version === generation.current) setProblem(e as Error);
    } finally {
      if (version === generation.current) setLoading(false);
    }
  }, []);
  useEffect(() => {
    void reload();
  }, [reload]);
  useEffect(() => {
    if (toast) {
      const t = setTimeout(() => setToast(""), 2800);
      return () => clearTimeout(t);
    }
  }, [toast]);
  const mutate = useCallback(async (c: Command) => {
    if (
      (c.type === "note.meta" &&
        !("pinned" in c.patch || "favorite" in c.patch)) ||
      c.type === "note.delete" ||
      c.type === "note.rename"
    )
      await savePendingEditor(c.id);
    if (c.type === "folder.delete" || (c.type === "note.create" && !c.recover))
      await savePendingEditors();
    const version = ++generation.current;
    mutations.current++;
    try {
      const result = await execute(c);
      if (c.type === "note.meta" && c.patch.archivedAt)
        setToast("已归档；若有关联待办，可继续在计划中处理。");
      if (version === generation.current) {
        setData(result);
        setProblem(null);
      }
      return result;
    } catch (e) {
      // Settings display their own errors beside the form. A cancelled
      // confirmation leaves the page as it was, without an error banner.
      if (c.type !== "preferences" && !isCancelled(e)) setProblem(e as Error);
      throw e;
    } finally {
      mutations.current--;
    }
  }, []);
  const run = useCallback(
    async (c: Command) => {
      await mutate(c);
    },
    [mutate],
  );
  const [recovery, setRecovery] = useState(false);
  useEffect(() => {
    const show = () => setRecovery(true);
    window.addEventListener("gulunote:recovery", show);
    return () => window.removeEventListener("gulunote:recovery", show);
  }, []);
  const [pendingCount, setPendingCount] = useState(0);
  const [syncMessage, setSyncMessage] = useState("");
  const [syncError, setSyncError] = useState<Error | null>(null);
  const [syncCollapsed, setSyncCollapsed] = useState(false);
  const [syncBusy, setSyncBusy] = useState(false);
  const acceptSync = useCallback(
    (result: Awaited<ReturnType<typeof synchronize>>, version: number) => {
      if (result.data && version === generation.current && !mutations.current) {
        setData(result.data);
        setProblem((old) => (isNetworkError(old) ? null : old));
        setLoading(false);
      }
      setPendingCount(result.pending);
      setSyncMessage(result.message);
      setSyncError(null);
      if (!result.message && !result.pending) setSyncCollapsed(false);
    },
    [],
  );
  const [drafts, setDrafts] = useState<Awaited<
    ReturnType<typeof listDrafts>
  > | null>(null);
  useEffect(() => {
    if (demoMode) return;
    let active = true;
    const sync = async () => {
      const version = generation.current;
      try {
        const result = await synchronize();
        if (!active) return;
        acceptSync(result, version);
      } catch (e) {
        if (active) {
          setSyncError(e as Error);
          setSyncMessage(
            (e as Error).message || "连接不可用，草稿保留在浏览器",
          );
          setPendingCount(await pending());
        }
      }
    };
    void sync();
    const timer = setInterval(() => void sync(), 5000);
    window.addEventListener("online", sync);
    window.addEventListener("focus", sync);
    return () => {
      active = false;
      clearInterval(timer);
      window.removeEventListener("online", sync);
      window.removeEventListener("focus", sync);
    };
  }, [acceptSync]);
  const disconnected = isNetworkError(problem) || isNetworkError(syncError);
  const offlineNotice = !recovery && isNetworkError(syncError);
  const error =
    isNetworkError(problem) && data && syncMessage
      ? ""
      : problem?.message || "";
  return (
    <LibraryContext.Provider
      value={{
        data,
        loading,
        error,
        disconnected,
        accessDenied: [problem, syncError].some((e) =>
          [401, 403].includes((e as { status?: number } | null)?.status ?? 0),
        ),
        reload,
        run,
        runTask: mutate,
        replace: setData,
        notify: setToast,
        mode: demoMode ? "demo" : "api",
      }}
    >
      {!demoMode &&
        (recovery ||
          (data && !syncCollapsed && (pendingCount > 0 || syncMessage))) && (
          <div className="sync-status" role="status" data-brief={offlineNotice}>
            {pendingCount > 0 && <>待同步或已隔离 {pendingCount} 项 </>}
            {offlineNotice ? (
              <>
                <span>连接中断，恢复后自动同步</span>
                <button
                  className="text-button"
                  onClick={() => setRecovery(true)}
                >
                  同步与草稿
                </button>
              </>
            ) : (
              syncMessage || (pendingCount ? "等待同步" : "内容已同步")
            )}
            <button
              className="text-button"
              onClick={() => {
                setRecovery(false);
                setSyncCollapsed(true);
              }}
              aria-label="收起同步与草稿"
            >
              收起
            </button>
            {!offlineNotice && (
              <>
                <button
                  disabled={syncBusy}
                  onClick={() => {
                    const version = generation.current;
                    setSyncBusy(true);
                    void synchronize()
                      .then((result) => acceptSync(result, version))
                      .catch((e) => {
                        setSyncError(e);
                        setSyncMessage(e.message);
                      })
                      .finally(() => setSyncBusy(false));
                  }}
                >
                  {syncBusy ? "正在同步…" : "重试同步"}
                </button>
                <button
                  onClick={() =>
                    void listDrafts()
                      .then(setDrafts)
                      .catch((e) => setProblem(e))
                  }
                >
                  本机草稿
                </button>
                <button
                  onClick={() =>
                    void exportLocalDrafts()
                      .then((d) => {
                        const a = document.createElement("a");
                        a.href = URL.createObjectURL(
                          new Blob([JSON.stringify(d)], {
                            type: "application/json",
                          }),
                        );
                        a.download = "GuLuNote-local-drafts.json";
                        a.click();
                        URL.revokeObjectURL(a.href);
                      })
                      .catch((e) => setProblem(e))
                  }
                >
                  取出本机草稿
                </button>
              </>
            )}
          </div>
        )}
      {drafts && (
        <Modal title="本机草稿" onClose={() => setDrafts(null)}>
          <p>
            包含其他标签页及旧知识库的草稿。旧知识库草稿只供取出核对，不会自动提交。
          </p>
          {!drafts.length && (
            <p>没有未提交草稿；待同步内容也可通过“取出本机草稿”导出。</p>
          )}
          {drafts.map((d) => (
            <div className="file-row" key={d.key}>
              <strong>{d.title || "未命名笔记"}</strong>
              <small>
                {new Date(d.updatedAt).toLocaleString()} · {d.noteId} · 知识库{" "}
                {d.epoch}
              </small>
              <button
                onClick={() =>
                  downloadBlob(
                    new Blob([d.body], { type: "text/markdown;charset=utf-8" }),
                    safeName(d.title) + "-草稿.md",
                  )
                }
              >
                下载草稿
              </button>
              <button
                onClick={async () => {
                  if (
                    !(await discard(
                      "放弃这份本机草稿和未发送的保存？此操作无法撤销。",
                      "放弃草稿",
                    ))
                  )
                    return;
                  try {
                    await discardDraft(d.key, d.seq, d);
                    setDrafts(await listDrafts());
                  } catch (error) {
                    setToast((error as Error).message);
                  }
                }}
              >
                放弃此草稿
              </button>
            </div>
          ))}
        </Modal>
      )}
      {children}
      {toast && (
        <div className="toast" role="status">
          {toast}
        </div>
      )}
    </LibraryContext.Provider>
  );
}
export const useLibrary = () => useContext(LibraryContext);

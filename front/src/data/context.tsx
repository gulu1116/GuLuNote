import { savePendingEditor, savePendingEditors } from "./pending-editor";
import { synchronize, pending, exportLocalDrafts, listDrafts } from "./server";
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
import { loadLibrary, execute, type Command, demoMode } from "./repository";
type Context = {
  data: LibraryData | null;
  loading: boolean;
  error: string;
  reload: () => Promise<void>;
  run: (c: Command) => Promise<void>;
  replace: (d: LibraryData) => void;
  notify: (s: string) => void;
  mode: "demo" | "api";
};
const LibraryContext = createContext<Context>(null!);
export function LibraryProvider({ children }: { children: ReactNode }) {
  const [data, setData] = useState<LibraryData | null>(null),
    [loading, setLoading] = useState(true),
    [error, setError] = useState(""),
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
        setError("");
      }
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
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
  const run = useCallback(async (c: Command) => {
    if (
      c.type === "note.meta" ||
      c.type === "note.delete" ||
      c.type === "note.rename"
    )
      await savePendingEditor(c.id);
    if (c.type === "folder.delete" || c.type === "note.create")
      await savePendingEditors();
    const version = ++generation.current;
    mutations.current++;
    try {
      const result = await execute(c);
      if (c.type === "note.meta" && c.patch.archivedAt)
        setToast("已归档；若有关联待办，可继续在计划中处理。");
      if (version === generation.current) {
        setData(result);
        setError("");
      }
    } catch (e) {
      setError((e as Error).message);
      throw e;
    } finally {
      mutations.current--;
    }
  }, []);
  const [recovery, setRecovery] = useState(false);
  useEffect(() => {
    const show = () => setRecovery(true);
    window.addEventListener("gulunote:recovery", show);
    return () => window.removeEventListener("gulunote:recovery", show);
  }, []);
  const [pendingCount, setPendingCount] = useState(0);
  const [syncMessage, setSyncMessage] = useState("");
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
        if (result.data && version === generation.current && !mutations.current)
          setData(result.data);
        setPendingCount(result.pending);
        setSyncMessage(result.message);
      } catch (e) {
        if (active) {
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
  }, []);
  return (
    <LibraryContext.Provider
      value={{
        data,
        loading,
        error,
        reload,
        run,
        replace: setData,
        notify: setToast,
        mode: demoMode ? "demo" : "api",
      }}
    >
      {!demoMode && (recovery || pendingCount > 0 || syncMessage) && (
        <div className="sync-status" role="status">
          {pendingCount > 0 && <>待同步或已隔离 {pendingCount} 项 </>}
          {syncMessage || (pendingCount ? "等待同步" : "内容已同步")}
          <button
            className="text-button"
            onClick={() => setRecovery(false)}
            aria-label="收起同步与草稿"
          >
            收起
          </button>
          <button
            onClick={() =>
              void synchronize()
                .then((r) => {
                  if (r.data) setData(r.data);
                  setPendingCount(r.pending);
                  setSyncMessage(r.message);
                })
                .catch((e) => setError(e.message))
            }
          >
            重试同步
          </button>
          <button
            onClick={() =>
              void listDrafts()
                .then(setDrafts)
                .catch((e) => setError(e.message))
            }
          >
            本机草稿
          </button>
          <button
            onClick={() =>
              void exportLocalDrafts().then((d) => {
                const a = document.createElement("a");
                a.href = URL.createObjectURL(
                  new Blob([JSON.stringify(d)], { type: "application/json" }),
                );
                a.download = "GuLuNote-local-drafts.json";
                a.click();
                URL.revokeObjectURL(a.href);
              })
            }
          >
            取出本机草稿
          </button>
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

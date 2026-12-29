import { useState, useEffect, useMemo, type ReactNode } from "react";
import {
  Link,
  Navigate,
  useLocation,
  useNavigate,
  useParams,
} from "react-router-dom";
import { useLibrary } from "../data/context";
import { local } from "../data/note-cache";
import { RecoverNote } from "../pages/Trash";
import {
  api,
  getLibraryEpoch,
  getAuthorizationVersion,
  libraryScope,
  recoveryScope,
} from "../data/session";
import { recoveryGroup, type RecoveryGroup } from "../data/listing";
import { workspace, remember } from "../data/workspace";
import { sectionNames, type LibraryData, uid } from "../data/types";
import { isNetworkError } from "../lib/network-errors";

async function conflict() {
  const epoch = getLibraryEpoch();
  const queue = await (await local).getAll("outbox");
  return queue.find((x) => x.library_epoch === epoch && x.blocked_reason)
    ?.note_id;
}

export function ConflictNotice() {
  const { mode, data } = useLibrary();
  const [blocked, setBlocked] = useState(false);
  useEffect(() => {
    let active = true;
    if (mode === "api" && data)
      void conflict()
        .then((id) => {
          if (active) setBlocked(!!id);
        })
        .catch(() => {});
    return () => {
      active = false;
    };
  }, [mode, data]);
  return blocked ? (
    <button
      className="secondary"
      onClick={() => window.dispatchEvent(new Event("gulunote:recovery"))}
    >
      有待处理的编辑冲突 · 打开草稿
    </button>
  ) : null;
}

export function ArchiveRedirect() {
  const { search } = useLocation();
  const params = new URLSearchParams(search);
  params.set("archived", "1");
  return <Navigate to={"/library?" + params} replace />;
}

async function collection(id: string) {
  const result = await api("/ai/collections");
  if (!id || !result.items.some((c: { id: string }) => c.id === id))
    throw Error("原合集已失效");
}

export async function checkNote(
  id: string,
  data: LibraryData,
  demo: boolean,
  active = () => true,
) {
  const note = data.notes.find((n) => n.id === id);
  if (demo) {
    if (!note) throw Error("原文档已失效");
    return { title: note.title, body: note.body };
  }
  // 拒读只限制该库代和原 ID 的离线打开，不删除缓存或独立草稿。
  const scope = recoveryScope();
  const library = libraryScope();
  const key = ["note-access-denied", library, id];
  const db = await local;
  const before = await db.get("state", key);
  let item;
  try {
    item = await api("/notes/" + encodeURIComponent(id), { cache: "no-store" });
  } catch (e) {
    if (
      [401, 403, 404, 410].includes((e as { status: number }).status) &&
      library === libraryScope()
    )
      await db.put("state", uid(), key);
    if (
      !isNetworkError(e) ||
      !note?.cached ||
      scope !== recoveryScope() ||
      (await db.get("state", key))
    )
      throw e;
    if (note.bodyLoaded !== false)
      return { title: note.title, body: note.body };
    return;
  }
  if (
    item?.id !== id ||
    item.library_id + "." + item.library_epoch !== library ||
    item.authorization_version !== getAuthorizationVersion() ||
    typeof item.markdown !== "string" ||
    !item.edit_token ||
    !active() ||
    scope !== recoveryScope()
  )
    throw Error("无法核实原文档");
  // 迟到成功不得解除请求开始后新增的拒读标记，跨页比较和删除在同一事务内。
  const tx = db.transaction("state", "readwrite");
  const latest = await tx.store.get(key);
  if (latest !== before || !active() || scope !== recoveryScope())
    throw Error("请重新核对原文档");
  if (latest) await tx.store.delete(key);
  await tx.done;
  return { title: String(item.title), body: item.markdown };
}

export async function startup(data: LibraryData, demo: boolean) {
  const prefs = workspace();
  const blocked = !demo && (await conflict());
  if (blocked) return "/notes/" + encodeURIComponent(blocked);
  if (!prefs.start || prefs.start === "home") return "/home";
  if (prefs.start === "planner") return "/planner?view=day";
  if (prefs.start === "last" && prefs.last) {
    await checkNote(prefs.last, data, demo);
    return "/notes/" + encodeURIComponent(prefs.last);
  }
  if (prefs.start.startsWith("collection:") && !demo) {
    const id = prefs.start.slice(11);
    await collection(id);
    return "/knowledge?collection=" + encodeURIComponent(id);
  }
  throw Error("启动目标不可用");
}

export function Startup() {
  const { data, mode } = useLibrary();
  const [target, setTarget] = useState("");
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let live = true;
    void startup(data!, mode === "demo")
      .then((path) => {
        if (live) setTarget(path);
      })
      .catch(() => {
        if (live) setFailed(true);
      });
    return () => {
      live = false;
    };
  }, []);
  if (failed)
    return <Navigate replace to="/home" state={{ startupFailed: true }} />;
  return target ? (
    <Navigate replace to={target} />
  ) : (
    <p role="status">正在核对启动目标…</p>
  );
}

export function Target({ children }: { children: ReactNode }) {
  const { id, folderId, section } = useParams();
  const { pathname, search, key: entry } = useLocation();
  const navigate = useNavigate();
  const { mode, data, reload } = useLibrary();
  const [attempt, setAttempt] = useState(0);
  const scope = useMemo(recoveryScope, [id, entry, attempt]);
  const [state, setState] = useState<{
    key: string;
    error?: string;
    redirect?: string;
    group?: RecoveryGroup | null;
  }>();
  const params = new URLSearchParams(search);
  const chosen = pathname === "/knowledge" ? params.get("collection") : null;
  const key = JSON.stringify([
    libraryScope(),
    id,
    folderId,
    section,
    chosen,
    attempt,
  ]);
  useEffect(() => {
    let active = true;
    async function resolve() {
      if (id) {
        if (scope !== recoveryScope()) throw Error();
        await checkNote(id, data!, mode === "demo", () => active);
        if (scope !== recoveryScope()) throw Error();
        if (active && !data!.notes.some((n) => n.id === id)) await reload();
        if (scope !== recoveryScope()) throw Error();
        if (active) {
          const prefs = workspace();
          try {
            if (prefs.start === "last" || prefs.recent)
              remember({
                ...(prefs.start === "last" ? { last: id } : {}),
                ...(prefs.recent
                  ? {
                      opened: [
                        id,
                        ...(prefs.opened || []).filter((k) => k !== id),
                      ].slice(0, 30),
                    }
                  : {}),
              });
          } catch {}
        }
      }
      if (chosen !== null) await collection(chosen);
      if (folderId) {
        if (!section || !Object.hasOwn(sectionNames, section))
          throw Error("原分区不可用");
        if (!["root", "favorites"].includes(folderId)) {
          let actual: string | undefined;
          if (mode === "demo")
            actual = data!.folders.find((f) => f.id === folderId)?.section;
          else {
            const path = await api(
              "/folders/" + encodeURIComponent(folderId) + "/path",
            );
            const roots = await api("/sections");
            if (path.items.at(-1)?.id !== folderId) throw Error("原目录不可用");
            actual = roots.items.find(
              (r: { root_folder_id: string }) =>
                r.root_folder_id === path.items[0]?.id,
            )?.code;
          }
          if (!actual) throw Error("无法核实目录位置");
          if (actual !== section)
            return (
              "/sections/" +
              actual +
              "/folders/" +
              encodeURIComponent(folderId) +
              search
            );
        }
      }
    }
    void resolve()
      .then((redirect) => {
        if (active) setState({ key, redirect });
      })
      .catch(async (e) => {
        if (!active) return;
        // 缺失只触发定点核对。拒绝、永久失效和未知结果共用无详情提示。
        const group =
          id && mode === "api" && [404, 410].includes(e?.status)
            ? await recoveryGroup(id, scope)
            : null;
        if (active)
          setState({
            group,
            key,
            error: id
              ? "暂时无法读取原笔记。"
              : isNetworkError(e)
                ? "连接中断，无法核对目标"
                : e.message || "原目标暂不可用",
          });
      });
    return () => {
      active = false;
    };
  }, [key]);
  if (state?.key !== key) return <p role="status">正在核对原目标…</p>;
  if (state.redirect) return <Navigate replace to={state.redirect} />;
  if (state.error)
    return (
      <section className="content-panel glass">
        <h1>原链接暂时无法打开</h1>
        {id && state.group && scope === recoveryScope() ? (
          <RecoverNote
            key={key}
            noteId={id}
            scope={scope}
            group={state.group}
            recheck={() => setAttempt((v) => v + 1)}
          />
        ) : (
          <p role="alert">{state.error}</p>
        )}
        <div className="action-row">
          {id && window.history.state?.idx > 0 ? (
            <button className="secondary" onClick={() => navigate(-1)}>
              返回上一页
            </button>
          ) : (
            <Link to="/home">返回工作台</Link>
          )}
          <Link to="/settings/features">修复启动页</Link>
          {folderId && <Link to="/trash">在回收站查找</Link>}
          <button
            className="secondary"
            autoFocus
            onClick={() => setAttempt((v) => v + 1)}
          >
            重新核对
          </button>
        </div>
      </section>
    );
  return children;
}

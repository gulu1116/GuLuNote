import { applyDemoTask, taskRequest, type TaskCommand } from "./tasks";
import {
  loadServer,
  executeServer,
  uploadServer,
  draftPut,
  draftGet,
  draftClear,
  askServer,
} from "./server";
export { resolveCreated } from "./server";
import { openDB } from "idb";
import { seed } from "./seed";
import {
  type LibraryData,
  type Note,
  type Folder,
  type Preferences,
  type Answer,
  uid,
} from "./types";
import {
  descendants,
  validateFolder,
  folderPath,
  searchNotes,
  notesInScope,
} from "../lib/domain";
export const demoMode = import.meta.env.VITE_DATA_MODE === "demo";
const base = import.meta.env.VITE_API_BASE || "/api/v1";
const db = openDB("gulunote-front-v1", 1, {
  upgrade(db) {
    db.createObjectStore("library");
    db.createObjectStore("drafts");
  },
});
export type Command =
  | { type: "note.create"; note: Note; recover?: boolean }
  | {
      type: "note.content";
      session?: import("./edit-session").EditSession;
      id: string;
      libraryEpoch?: string;
      title: string;
      body: string;
      manual: boolean;
    }
  | {
      type: "note.meta";
      original?: Note;
      id: string;
      patch: Partial<
        Pick<
          Note,
          | "note_type"
          | "remark"
          | "next_step"
          | "section"
          | "folderId"
          | "tags"
          | "pinned"
          | "favorite"
          | "archivedAt"
        >
      >;
    }
  | { type: "note.rename"; original?: Note; id: string; title: string }
  | { type: "note.delete"; id: string }
  | { type: "folder.save"; folder: Folder }
  | { type: "folder.delete"; id: string }
  | TaskCommand
  | { type: "task.page"; cursor: string }
  | {
      type: "history.restore";
      original?: Note;
      token?: string;
      id: string;
      versionId: string;
    }
  | {
      type: "preferences";
      preferences: Preferences;
      form?: string;
      review?: (lines: string[]) => Promise<boolean>;
    }
  | { type: "asset.delete"; id: string; note: Note };
export async function request<T>(
  path: string,
  options: RequestInit = {},
): Promise<T> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 15000);
  try {
    const res = await fetch(base + path, {
      ...options,
      signal: options.signal || controller.signal,
      headers: {
        ...(options.body instanceof FormData
          ? {}
          : { "Content-Type": "application/json" }),
        ...options.headers,
      },
    });
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      throw Error(
        body.error?.message ||
          body.message ||
          `请求失败（${res.status}），请重试`,
      );
    }
    if (res.status === 204) return undefined as T;
    return await res.json();
  } catch (e) {
    if (e instanceof TypeError)
      throw Error("无法连接本地服务，请检查连接后重试");
    throw e;
  } finally {
    clearTimeout(timer);
  }
}
export async function loadLibrary(): Promise<LibraryData> {
  if (!demoMode) return loadServer();
  const database = await db;
  let data = await database.get("library", "state");
  if (!data) {
    data = seed();
    await database.put("library", data, "state");
  }
  return data;
}
export function applyCommand(data: LibraryData, c: Command): LibraryData {
  const d = structuredClone(data);
  const n = "id" in c ? d.notes.find((x) => x.id === c.id) : undefined;
  switch (c.type) {
    case "note.create":
      d.notes.unshift(c.note);
      break;
    case "note.content": {
      if (!n) throw Error("原笔记已删除，本机草稿仍保留");
      n.title = c.title.trim() || "未命名笔记";
      n.body = c.body;
      n.updatedAt = new Date().toISOString();
      n.revision = String(BigInt(n.revision) + 1n);
      if (c.manual) {
        const latest = d.versions.find((v) => v.noteId === n.id);
        if (!latest || latest.title !== n.title || latest.body !== n.body)
          d.versions.unshift({
            id: uid(),
            noteId: n.id,
            title: n.title,
            body: n.body,
            createdAt: n.updatedAt,
          });
        const keep = d.versions
          .filter((v) => v.noteId === n.id)
          .slice(0, d.preferences.historyLimit)
          .map((v) => v.id);
        d.versions = d.versions.filter(
          (v) => v.noteId !== n.id || keep.includes(v.id),
        );
      }
      break;
    }
    case "note.rename":
      if (!n) throw Error("笔记不存在");
      n.title = c.title.trim() || "未命名笔记";
      n.revision = String(BigInt(n.revision) + 1n);
      n.updatedAt = new Date().toISOString();
      break;
    case "note.meta":
      if (!n) throw Error("笔记不存在");
      Object.assign(n, c.patch);
      if (n.section === "inbox") n.favorite = false;
      if (n.folderId) {
        const folder = d.folders.find((f) => f.id === n.folderId);
        if (!folder || folder.section !== n.section)
          throw Error("请选择当前分区中的有效目录");
      }
      break;
    case "note.delete":
      d.notes = d.notes.filter((x) => x.id !== c.id);
      d.versions = d.versions.filter((x) => x.noteId !== c.id);
      d.assets = d.assets.filter((x) => x.noteId !== c.id);
      break;
    case "folder.save": {
      validateFolder(d.folders, c.folder);
      const existing = d.folders.find((f) => f.id === c.folder.id);
      if (existing) {
        const ids = descendants(d.folders, existing.id);
        d.folders.forEach((f) => {
          if (ids.has(f.id)) f.section = c.folder.section;
        });
        d.notes.forEach((n) => {
          if (n.folderId && ids.has(n.folderId)) {
            n.section = c.folder.section;
            if (n.section === "inbox") n.favorite = false;
          }
        });
        Object.assign(existing, c.folder);
      } else d.folders.push(c.folder);
      break;
    }
    case "folder.delete": {
      const ids = descendants(d.folders, c.id);
      const notes = new Set(
        d.notes
          .filter((n) => n.folderId && ids.has(n.folderId))
          .map((n) => n.id),
      );
      d.folders = d.folders.filter((f) => !ids.has(f.id));
      d.notes = d.notes.filter((n) => !notes.has(n.id));
      d.versions = d.versions.filter((v) => !notes.has(v.noteId));
      d.assets = d.assets.filter((a) => !notes.has(a.noteId));
      break;
    }
    case "task.create":
    case "task.patch":
    case "task.transition":
    case "task.complete":
      applyDemoTask(d, c);
      break;
    case "task.page":
      break;
    case "history.restore": {
      const v = d.versions.find(
        (v) => v.id === c.versionId && v.noteId === c.id,
      );
      if (!v || !n) throw Error("版本或笔记已不存在");
      n.title = v.title;
      n.body = v.body;
      n.revision = String(BigInt(n.revision) + 1n);
      n.updatedAt = new Date().toISOString();
      break;
    }
    case "preferences":
      d.preferences = c.preferences;
      break;
    case "asset.delete":
      d.assets = d.assets.filter((a) => a.id !== c.id);
      break;
  }
  return d;
}
function apiCommand(c: Command): [string, string, unknown] {
  switch (c.type) {
    case "note.create":
      return ["/notes", "POST", c.note];
    case "note.content":
      return [
        `/notes/${c.id}/content`,
        "PUT",
        {
          title: c.title,
          body: c.body,
          save_kind: c.manual ? "manual" : "auto",
          operation_id: uid(),
        },
      ];
    case "note.rename":
      return [`/notes/${c.id}/title`, "PUT", { title: c.title }];
    case "note.meta":
      return [`/notes/${c.id}`, "PATCH", c.patch];
    case "note.delete":
      return [`/notes/${c.id}`, "DELETE", {}];
    case "folder.save":
      return [`/folders/${c.folder.id}`, "PUT", c.folder];
    case "folder.delete":
      return [`/folders/${c.id}`, "DELETE", {}];
    case "task.create":
    case "task.patch":
    case "task.transition":
    case "task.complete": {
      const request = taskRequest(c);
      return [request.path, request.method, request.body];
    }
    case "task.page":
      return ["/tasks?cursor=" + encodeURIComponent(c.cursor), "GET", {}];
    case "history.restore":
      return [`/notes/${c.id}/versions/${c.versionId}/restore`, "POST", {}];
    case "preferences":
      return ["/settings", "PATCH", c.preferences];
    case "asset.delete":
      return [`/assets/${c.id}`, "DELETE", {}];
  }
}
export async function execute(c: Command) {
  if (!demoMode) {
    return executeServer(c);
  }
  const database = await db;
  const tx = database.transaction("library", "readwrite");
  const data = (await tx.store.get("state")) || seed();
  const next = applyCommand(data, c);
  await tx.store.put(next, "state");
  await tx.done;
  return next;
}
export async function putDraft(
  id: string,
  title: string,
  body: string,
  epoch?: string,
) {
  if (!demoMode) return draftPut(id, title, body, epoch);
  await (
    await db
  ).put("drafts", { id, title, body, updatedAt: Date.now() }, id);
}
export async function getDraft(
  id: string,
  epoch?: string,
): Promise<{ title: string; body: string; updatedAt: number } | undefined> {
  if (!demoMode) return draftGet(id, epoch);
  return (await db).get("drafts", id);
}
export async function clearDraft(id: string, epoch?: string) {
  if (!demoMode) return draftClear(id, epoch);
  await (await db).delete("drafts", id);
}
export async function uploadAsset(
  noteId: string,
  file: File,
  options: import("./server").UploadOptions = {},
  epoch?: string,
) {
  if (!demoMode) {
    return uploadServer(noteId, file, epoch, options);
  }
  if (options.signal?.aborted)
    throw new DOMException("上传已取消", "AbortError");
  const database = await db;
  const tx = database.transaction("library", "readwrite");
  const d: LibraryData = await tx.store.get("state");
  if (!d.notes.some((n) => n.id === noteId)) throw Error("笔记不存在");
  if (
    !file.type.startsWith("image/") &&
    file.size > d.preferences.attachmentLimit * 1024 * 1024
  )
    throw Error(
      `附件超过当前 ${d.preferences.attachmentLimit} MiB 上限，可在设置中调整`,
    );
  d.assets.push({
    id: uid(),
    noteId,
    name: file.name,
    type: file.type,
    size: file.size,
    blob: file,
    createdAt: new Date().toISOString(),
  });
  await tx.store.put(d, "state");
  await tx.done;
  return { ...d, uploadedAssetId: d.assets.at(-1)!.id };
}
export async function askLibrary(
  question: string,
  scope: string | string[],
  data: LibraryData,
  signal: AbortSignal,
  onProgress?: (r: any) => void,
  includeArchived = false,
  sessionId?: string,
  options: import("./types").QuestionOptions = {},
): Promise<Answer> {
  if (!demoMode)
    return askServer(
      question,
      scope,
      signal,
      onProgress,
      includeArchived,
      sessionId,
      options,
    );
  await new Promise<void>((resolve, reject) => {
    const t = setTimeout(resolve, 500);
    signal.addEventListener(
      "abort",
      () => {
        clearTimeout(t);
        reject(new DOMException("已停止", "AbortError"));
      },
      { once: true },
    );
  });
  const candidates = notesInScope(
    data.notes,
    data.folders,
    scope,
    includeArchived,
  );
  const found = searchNotes(candidates, question).slice(0, 3);
  return {
    mock: true,
    text: found.length
      ? "以下是当前范围中匹配的笔记原文。演示模式仅验证检索与引用，不生成真实模型回答。"
      : "当前范围中没有足够的关键词匹配依据。可以简化问题中的关键词，或调整检索范围。",
    evidence: found.map((n, i) => ({
      id: `E${i + 1}`,
      noteId: n.id,
      title: n.title,
      path: folderPath(data.folders, n.folderId, n.section),
      quote: n.body.slice(0, 450),
      revision: n.revision,
    })),
  };
}
export async function restoreDemo(data: LibraryData) {
  if (!demoMode) throw Error("真实知识库恢复需通过服务端预检与恢复任务");
  const database = await db;
  const tx = database.transaction(["library", "drafts"], "readwrite");
  await tx.objectStore("library").put(data, "state");
  await tx.objectStore("drafts").clear();
  await tx.done;
  return data;
}

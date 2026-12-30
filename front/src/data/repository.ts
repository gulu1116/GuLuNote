import { applyDemoTask } from "./tasks";
import { loadServer } from "./server";
import type { Input } from "./edit-session";
import { draftPut, draftGet } from "./drafts";
import { executeServer, type Command } from "./commands";
import { uploadServer } from "./uploads";
import { askServer } from "./ai";
import { openDB } from "idb";
import { atomicWrite } from "./idb";
import { seed } from "./seed";
import {
  type LibraryData,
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
let store: ReturnType<typeof openDB>;
function demoDB() {
  return store ??= openDB("gulunote-front-v1", 1, {
    upgrade(db) {
      db.createObjectStore("library");
      db.createObjectStore("drafts");
    },
  });
}
export async function loadLibrary(): Promise<LibraryData> {
  if (!demoMode) return loadServer();
  const database = await demoDB();
  const data = await database.get("library", "state");
  if (data) return data;
  // 另一个窗口可能已在首次读取后写入或恢复了演示库。
  return atomicWrite(database, ["library"], async (tx) => {
    const library = tx.objectStore("library");
    const current = await library.get("state");
    if (current) return current;
    const initial = seed();
    await library.put(initial, "state");
    return initial;
  });
}
export function applyCommand(data: LibraryData, c: Command): LibraryData {
  // IndexedDB 已返回独立副本。仅复制命令写入的行，保留调用方持有的旧快照。
  const d = { ...data };
  switch (c.type) {
    case "note.create":
      d.notes = [c.note, ...data.notes];
      break;
    case "note.content":
    case "note.rename":
    case "history.restore":
    case "note.meta": {
      const i = data.notes.findIndex((n) => n.id === c.id);
      if (i < 0) {
        if (c.type === "note.content") throw Error("原笔记已删除，本机草稿仍保留");
        if (c.type === "history.restore") throw Error("版本或笔记已不存在");
        throw Error("笔记不存在");
      }
      const n = { ...data.notes[i] };
      d.notes = data.notes.slice();
      d.notes[i] = n;
      if (c.type === "note.meta") {
        Object.assign(n, c.patch);
        if (n.section === "inbox") n.favorite = false;
        if (n.folderId) {
          const folder = d.folders.find((f) => f.id === n.folderId);
          if (!folder || folder.section !== n.section)
            throw Error("请选择当前分区中的有效目录");
        }
        break;
      }
      if (c.type === "history.restore") {
        const v = d.versions.find((v) => v.id === c.versionId && v.noteId === c.id);
        if (!v) throw Error("版本或笔记已不存在");
        n.title = v.title;
        n.body = v.body;
      } else {
        n.title = c.title.trim() || "未命名笔记";
        if (c.type === "note.content") n.body = c.body;
      }
      n.updatedAt = new Date().toISOString();
      n.revision = String(BigInt(n.revision) + 1n);
      if (c.type !== "note.content" || !c.manual) break;
      const { id: noteId, title, body, updatedAt: createdAt } = n;
      const latest = d.versions.find((v) => v.noteId === noteId);
      if (!latest || latest.title !== title || latest.body !== body)
        d.versions = [{ id: uid(), noteId, title, body, createdAt }, ...d.versions];
      const keep = new Set(
        d.versions
          .filter((v) => v.noteId === noteId)
          .slice(0, d.preferences.historyLimit)
          .map((v) => v.id),
      );
      d.versions = d.versions.filter((v) => v.noteId !== noteId || keep.has(v.id));
      break;
    }
    case "folder.save": {
      const { folder } = c;
      validateFolder(data.folders, folder);
      const existing = data.folders.find((f) => f.id === folder.id);
      if (!existing) {
        d.folders = [...data.folders, folder];
        break;
      }
      const { section } = folder;
      const ids = descendants(data.folders, existing.id);
      d.folders = data.folders.map((f) => {
        if (f === existing) return { ...f, ...folder };
        return ids.has(f.id) ? { ...f, section } : f;
      });
      d.notes = data.notes.map((n) => {
        if (!n.folderId || !ids.has(n.folderId)) return n;
        return { ...n, section, favorite: section === "inbox" ? false : n.favorite };
      });
      break;
    }
    case "note.delete":
    case "folder.delete": {
      const notes = new Set<string>();
      if (c.type === "note.delete") notes.add(c.id);
      else {
        const ids = descendants(d.folders, c.id);
        d.folders = d.folders.filter((f) => !ids.has(f.id));
        for (const n of d.notes)
          if (n.folderId && ids.has(n.folderId)) notes.add(n.id);
      }
      d.notes = d.notes.filter((n) => !notes.has(n.id));
      d.versions = d.versions.filter((v) => !notes.has(v.noteId));
      d.assets = d.assets.filter((a) => !notes.has(a.noteId));
      break;
    }
    case "task.create":
    case "task.patch":
    case "task.transition":
    case "task.complete":
      d.tasks = data.tasks.map((t) => (t.id === c.task.id ? { ...t } : t));
      applyDemoTask(d, c);
      break;
    case "preferences":
      d.preferences = c.preferences;
      break;
    case "asset.delete":
      d.assets = d.assets.filter((a) => a.id !== c.id);
      break;
  }
  return d;
}
export async function execute(c: Command) {
  if (!demoMode) return executeServer(c);
  const database = await demoDB();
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
  const database = await demoDB();
  await database.put("drafts", { id, title, body, updatedAt: Date.now() }, id);
}
export async function getDraft(
  id: string,
  epoch?: string,
): Promise<(Input & { updatedAt: number }) | undefined> {
  if (!demoMode) return draftGet(id, epoch);
  return (await demoDB()).get("drafts", id);
}
export async function clearDemoDraft(id: string, expected: Input) {
  // A peer may already have written newer input under this note ID.
  const tx = (await demoDB()).transaction("drafts", "readwrite");
  const draft = await tx.store.get(id);
  if (draft?.title === expected.title && draft.body === expected.body)
    await tx.store.delete(id);
  await tx.done;
}
export async function uploadAsset(
  noteId: string,
  file: File,
  options: import("./uploads").UploadOptions = {},
  epoch?: string,
) {
  if (!demoMode) {
    return uploadServer(noteId, file, epoch, options);
  }
  if (options.signal?.aborted)
    throw new DOMException("上传已取消", "AbortError");
  const database = await demoDB();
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
  const database = await demoDB();
  return atomicWrite(database, ["library", "drafts"], async (tx) => {
    await tx.objectStore("library").put(data, "state");
    await tx.objectStore("drafts").clear();
    return data;
  });
}

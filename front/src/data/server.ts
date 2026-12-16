import { mergeTask, readTask, sameScope, submitTask } from "./tasks";
import { isNetworkError, requestError } from "../lib/network-errors";
import { sanitizeKnowledgeCache } from "../lib/knowledge-cache";
import {
  local,
  migrateCache,
  rememberBodies,
  cacheHeaders,
  cachedBody,
  cacheMatches,
  pruneCachedBodies,
  type BodyIndex,
  type OfflinePin,
} from "./note-cache";
import { descendants } from "../lib/domain";
import { aiErrorMessage } from "../lib/ai-errors";
import {
  defaultPreferences,
  type LibraryData,
  type Task,
  type Note,
  type Folder,
  type Section,
  uid,
} from "./types";
import type { Command } from "./repository";
const hydrated = new Set<string>();
let settings: any = {};
let boot: any;
let state: LibraryData;
let tags: any[] = [];
let folderHeads = new Map<string, any>();
let refreshing: Promise<LibraryData> | undefined;
let syncNotice = "";
let online = true;
export const getLibraryEpoch = () => boot?.library_epoch || "";
export const getSyncNotice = () => syncNotice;
const aliases = new Map<string, string>();
export const resolveCreated = (id: string) => aliases.get(id) || id;
// Browsers clone sessionStorage when duplicating a tab. Each document needs its
// own writer identity; older drafts remain available through explicit recovery.
const writer = uid();
export async function api<T = any>(
  path: string,
  options: RequestInit = {},
  retrySession = true,
): Promise<T> {
  const fail = (cause: unknown): never => {
    const error = requestError(cause, options.signal || undefined);
    if (isNetworkError(error)) online = false;
    throw error;
  };
  const res = await fetch("/api/v1" + path, {
    ...options,
    signal: options.signal || AbortSignal.timeout(15000),
    headers: {
      "Content-Type": "application/json",
      ...(boot ? { "X-CSRF-Token": boot.csrf_token } : {}),
      ...options.headers,
    },
  }).catch(fail);
  const body = await res.json().catch((cause) => {
    if (cause?.name === "SyntaxError")
      return { error: { message: "服务返回了无法解析的响应" } };
    return fail(cause);
  });
  if (
    !res.ok &&
    body.error?.code === "CSRF_FAILED" &&
    retrySession &&
    path !== "/bootstrap"
  ) {
    await connect();
    return api<T>(path, options, false);
  }
  if (!res.ok)
    throw Object.assign(new Error(body.error?.message || "请求失败"), {
      code: body.error?.code,
      status: res.status,
    });
  if (!Object.prototype.hasOwnProperty.call(body, "data"))
    throw Error("服务返回了无效响应，请重试");
  return body.data;
}
let connecting: Promise<any> | undefined;
export function connect(): Promise<any> {
  if (!connecting)
    connecting = (async () => {
      boot = await api("/bootstrap");
      if (!online) syncNotice = "";
      online = true;
      await (await local).put("state", boot, "bootstrap");
      return boot;
    })().finally(() => {
      connecting = undefined;
    });
  return connecting;
}
export async function write(
  path: string,
  data: object = {},
  method = "POST",
  signal?: AbortSignal,
  keepalive = false,
) {
  if (!boot) await connect();
  return api(path, {
    method,
    signal,
    keepalive,
    body: JSON.stringify({
      operation_id: uid(),
      library_epoch: boot.library_epoch,
      ...data,
    }),
  });
}
// Keep the same operation after an uncertain response; a retry recovers its receipt.
export async function writeRecoverable(
  path: string,
  data: object,
  context: string,
) {
  if (!boot) await connect();
  const key = `gulunote.request.${JSON.stringify([boot.library_epoch, path, context, data])}`;
  const operation = sessionStorage.getItem(key) || uid();
  sessionStorage.setItem(key, operation);
  try {
    const result = await write(path, { ...data, operation_id: operation });
    sessionStorage.removeItem(key);
    return result;
  } catch (e) {
    const status = (e as { status?: number }).status;
    if (status && status < 500) sessionStorage.removeItem(key);
    throw e;
  }
}
async function all(path: string) {
  let rows: any[] = [];
  let cursor = "";
  do {
    const r = await api(
      path +
        (path.includes("?") ? "&" : "?") +
        "limit=100" +
        (cursor ? "&cursor=" + encodeURIComponent(cursor) : ""),
    );
    rows.push(...r.items);
    cursor = r.next_cursor || "";
  } while (cursor);
  return rows;
}
export function loadServer(): Promise<LibraryData> {
  if (!refreshing)
    refreshing = fetchServer()
      .catch(async (error) => {
        // A connection can fail after bootstrap too. Only reuse this library's cache.
        const cached = isNetworkError(error) ? await migrateCache() : undefined;
        if (!cached || cached.epoch !== boot?.library_epoch) throw error;
        state = cached.data;
        online = false;
        syncNotice = "当前使用浏览器缓存，修改将在连接恢复后同步";
        return state;
      })
      .finally(() => {
        refreshing = undefined;
      });
  return refreshing;
}
async function fetchServer(): Promise<LibraryData> {
  const cached = await migrateCache();
  try {
    await connect();
  } catch (e) {
    const db = await local;
    if (!cached) throw e;
    boot = {
      ...(await db.get("state", "bootstrap")),
      library_epoch: cached.epoch,
    };
    state = cached.data;
    online = false;
    syncNotice = "当前使用浏览器缓存，修改将在连接恢复后同步";
    return state;
  }
  const roots = boot.sections;
  const epoch = boot.library_epoch;
  const nextFolders = new Map();
  const fs: Folder[] = [];
  async function walk(parent: string, section: Section, root: string) {
    for (const f of await all(`/folders/${parent}/children`)) {
      nextFolders.set(f.id, f);
      fs.push({
        id: f.id,
        name: f.name,
        section,
        parentId: f.parent_id === root ? null : f.parent_id,
      });
      await walk(f.id, section, root);
    }
  }
  let nextTags: any[];
  let catalog: any;
  if (boot.capabilities.lazy_notes) {
    catalog = await api("/sync/catalog");
    for (const f of catalog.folders) {
      nextFolders.set(f.id, f);
      const r = roots.find((r: any) => r.id === f.section_id);
      fs.push({
        id: f.id,
        name: f.name,
        section: r.code,
        parentId: f.parent_id === r.root_folder_id ? null : f.parent_id,
      });
    }
    nextTags = catalog.tags;
  } else {
    for (const r of roots)
      await walk(r.root_folder_id, r.code, r.root_folder_id);
    nextTags = (await api("/tags")).items;
  }
  const ns: Note[] = [],
    vs: LibraryData["versions"] = [],
    assets: LibraryData["assets"] = [];
  const headers = await all(
    boot.capabilities.lifecycle ? "/notes?include_archived=true" : "/notes",
  );
  const headerMap = new Map<string, any>(headers.map((h: any) => [h.id, h]));
  const previousMap = new Map(state?.notes.map((n) => [n.id, n]) || []);
  const index: BodyIndex =
    (await (await local).get("state", "body_index:" + epoch)) || {};
  const pins: OfflinePin[] =
    (await (await local).get("state", "offline_pins")) || [];
  const pinned = new Set(
    headers
      .filter((h: any) =>
        pins.some((p) => {
          const r = roots.find((r: any) => r.code === p.section);
          return p.folderId
            ? descendants(fs, p.folderId).has(h.folder_id)
            : h.folder_id === r?.root_folder_id ||
                fs.some((f) => f.id === h.folder_id && f.section === p.section);
        }),
      )
      .map((h: any) => h.id),
  );
  if (boot.capabilities.lazy_notes) {
    appendBundle(
      {
        notes: headers.map((h: any) => ({ ...h, markdown: "" })),
        versions: [],
        assets: catalog.assets,
      },
      roots,
      ns,
      vs,
      assets,
      nextFolders,
      epoch,
    );
    for (const n of ns) {
      const h = headerMap.get(n.id);
      n.excerpt = h.excerpt || "";
      n.bodyLoaded = false;
      n.contentHash = h.content_hash;
      n.cached = cacheMatches(n, index[n.id]);
      const candidate = previousMap.get(n.id);
      const previous =
        candidate &&
        candidate.libraryEpoch === epoch &&
        candidate.bodyLoaded !== false
          ? candidate
          : undefined;
      if (previous && previous.contentHash === n.contentHash) {
        n.body = previous.body;
        n.bodyLoaded = true;
        vs.push(...state.versions.filter((v) => v.noteId === n.id));
      }
    }
  } else {
    for (let offset = 0; offset < headers.length; offset += 50)
      appendBundle(
        await api(
          "/sync/note-bundles?note_ids=" +
            headers
              .slice(offset, offset + 50)
              .map((h: any) => h.id)
              .join(","),
        ),
        roots,
        ns,
        vs,
        assets,
        nextFolders,
        epoch,
      );
  }
  const needed = boot.capabilities.lazy_notes
    ? ns
        .filter(
          (n) =>
            (pinned.has(n.id) && !n.cached) ||
            (hydrated.has(n.id) && n.bodyLoaded === false),
        )
        .map((n) => n.id)
    : [];
  for (let offset = 0; offset < needed.length; offset += 8) {
    const batch = await api(
      "/sync/note-bundles?note_ids=" +
        needed.slice(offset, offset + 8).join(","),
    );
    const loaded: Note[] = [],
      versions: LibraryData["versions"] = [],
      aa: LibraryData["assets"] = [];
    appendBundle(batch, roots, loaded, versions, aa, nextFolders, epoch);
    await rememberBodies({ notes: loaded, versions, assets: aa }, epoch);
    for (const n of loaded) {
      const at = ns.findIndex((h) => h.id === n.id);
      if (at >= 0) {
        ns[at].cached = true;
        if (hydrated.has(n.id)) {
          ns[at] = n;
          vs.push(...versions.filter((v) => v.noteId === n.id));
        }
      }
    }
  }
  const taskPage = await api("/tasks?limit=100");
  const tasks = taskPage.items.map(readTask);
  const taskScope = { library_id: boot.library_id, library_epoch: epoch };
  const nextSettings = await api("/settings");
  const nextState = {
    notes: ns,
    folders: fs,
    tasks,
    taskScope,
    taskCursor: taskPage.next_cursor,
    taskTotal: taskPage.total,
    taskListRevision: taskPage.list_revision,
    assets,
    versions: vs,
    preferences: {
      ...defaultPreferences,
      ...((await (await local).get("state", "preferences")) || {}),
      historyLimit: nextSettings.version_limit.value,
      attachmentLimit: nextSettings.attachment_max_bytes.value / 1048576,
      timezone: nextSettings.timezone?.value || "Asia/Shanghai",
      videoExtensions: nextSettings.video_extensions?.value || [
        ".mp4",
        ".webm",
      ],
    },
  };
  if ((await connect()).library_epoch !== epoch)
    throw Error("知识库已切换，请重新加载");
  if (!boot.capabilities.lazy_notes) await rememberBodies(nextState, epoch);
  await pruneCachedBodies(epoch, new Set(ns.map((n) => n.id)));
  await cacheHeaders(nextState, epoch);
  folderHeads = nextFolders;
  tags = nextTags;
  settings = nextSettings;
  state = nextState;
  sanitizeKnowledgeCache(state, epoch);
  return state;
}
function appendBundle(
  batch: any,
  roots: any[],
  ns: Note[],
  vs: LibraryData["versions"],
  assets: LibraryData["assets"],
  folderMap: Map<string, any> = folderHeads,
  epoch: string = boot.library_epoch,
) {
  for (const a of batch.assets)
    assets.push({
      id: a.id,
      noteId: a.owner_note_id,
      name: a.original_name,
      type: a.mime,
      size: a.bytes,
      createdAt: a.created_at,
      url: `/api/v1/assets/${a.id}/download`,
    });
  for (const v of batch.versions)
    vs.push({
      id: v.id,
      noteId: v.note_id,
      title: v.title,
      body: v.markdown,
      createdAt: v.created_at,
    });
  for (const n of batch.notes) {
    const f = folderMap.get(n.folder_id);
    const root = roots.find((r: any) => r.root_folder_id === n.folder_id);
    const section =
      root?.code ||
      roots.find((r: any) => r.id === f?.section_id)?.code ||
      state?.folders.find((f) => f.id === n.folder_id)?.section;
    ns.push({
      id: n.id,
      libraryEpoch: epoch,
      title: n.title,
      body: n.markdown,
      bodyLoaded: true,
      cached: true,
      contentHash: n.content_hash,
      excerpt: n.excerpt,
      archivedAt: n.archived_at,
      section,
      folderId: root ? null : n.folder_id,
      tags: n.tags || [],
      pinned: n.is_pinned,
      favorite: n.is_favorite,
      revision: n.revision,
      createdAt: n.created_at,
      updatedAt: n.updated_at,
    });
  }
}
async function refreshNotes(ids: string[]) {
  if (!state) return loadServer();
  const epoch = boot.library_epoch;
  const unique = [...new Set(ids)];
  const notes: Note[] = [],
    versions: LibraryData["versions"] = [],
    assets: LibraryData["assets"] = [];
  for (let offset = 0; offset < unique.length; offset += 50) {
    const batch = await api(
      "/sync/note-bundles?note_ids=" +
        unique.slice(offset, offset + 50).join(","),
    );
    appendBundle(
      batch,
      boot.sections,
      notes,
      versions,
      assets,
      folderHeads,
      epoch,
    );
  }
  if ((await connect()).library_epoch !== epoch)
    throw Error("知识库已切换，请重新加载；没有应用旧正文。");
  const selected = new Set(unique);
  state = {
    ...state,
    notes: [...state.notes.filter((n) => !selected.has(n.id)), ...notes],
    versions: [
      ...state.versions.filter((v) => !selected.has(v.noteId)),
      ...versions,
    ],
    assets: [...state.assets.filter((a) => !selected.has(a.noteId)), ...assets],
  };
  try {
    await rememberBodies({ notes, versions, assets }, epoch);
    await cacheHeaders(state, epoch);
  } catch {
    syncNotice =
      "正文已从服务读取，但浏览器缓存写入失败；请先不要离线，检查可用存储空间。";
    state = {
      ...state,
      notes: state.notes.map((n) =>
        selected.has(n.id) ? { ...n, cached: false } : n,
      ),
    };
  }
  return state;
}
export async function ensureServerNote(id: string): Promise<LibraryData> {
  if (refreshing) await refreshing;
  const note = state?.notes.find((n) => n.id === id);
  if (!note) throw Error("这篇笔记不存在或已删除");
  hydrated.delete(id);
  hydrated.add(id);
  while (hydrated.size > 12) {
    const evicted = hydrated.values().next().value!;
    hydrated.delete(evicted);
    state = {
      ...state,
      notes: state.notes.map((n) =>
        n.id === evicted ? { ...n, body: "", bodyLoaded: false } : n,
      ),
      versions: state.versions.filter((v) => v.noteId !== evicted),
    };
  }
  if (note.bodyLoaded !== false) return state;
  try {
    const result = await refreshNotes([id]);
    if (!result.notes.some((n) => n.id === id && n.bodyLoaded !== false))
      throw Error("正文当前无法读取，请刷新目录核对");
    return result;
  } catch (e) {
    const saved = await cachedBody(note.libraryEpoch || boot.library_epoch, id);
    if (
      !saved ||
      !cacheMatches(note, {
        revision: String(saved.note.revision),
        hash: saved.note.contentHash,
      })
    )
      throw Error("当前版本的正文尚未缓存，请联网后打开；没有写入空白内容。");
    state = {
      ...state,
      notes: state.notes.map((n) =>
        n.id === id
          ? { ...n, body: saved.note.body, bodyLoaded: true, cached: true }
          : n,
      ),
      versions: [
        ...state.versions.filter((v) => v.noteId !== id),
        ...saved.versions,
      ],
    };
    return state;
  }
}
export async function offlinePins(): Promise<OfflinePin[]> {
  return (await local).get("state", "offline_pins").then((p) => p || []);
}
export async function pinOfflineFolder(
  section: string,
  folderId: string | null,
) {
  try {
    await connect();
  } catch {
    throw Error("固定离线缓存需要先连接本机服务；已有缓存仍可阅读。");
  }
  const db = await local;
  const pins: OfflinePin[] = (await db.get("state", "offline_pins")) || [];
  const next = pins.some(
    (p) => p.section === section && p.folderId === folderId,
  )
    ? pins
    : [...pins, { section, folderId }];
  await db.put("state", next, "offline_pins");
  try {
    const data = await loadServer();
    if (!online) throw Error("缓存尚未完成，连接已中断。请联网后重试。");
    return data;
  } catch (e) {
    await db.put("state", pins, "offline_pins");
    throw e;
  }
}
export async function unpinOfflineFolder(
  section: string,
  folderId: string | null,
) {
  const db = await local;
  const pins: OfflinePin[] = (await db.get("state", "offline_pins")) || [];
  await db.put(
    "state",
    pins.filter((p) => p.section !== section || p.folderId !== folderId),
    "offline_pins",
  );
}
const root = (section: string) =>
  boot.sections.find((r: any) => r.code === section).root_folder_id;
let commands: Promise<unknown> = Promise.resolve();
export function executeServer(c: Command): Promise<LibraryData> {
  const operation = commands.catch(() => {}).then(() => applyServer(c));
  commands = operation;
  return operation;
}
async function applyServer(c: Command) {
  if (refreshing) await refreshing;
  if (!boot) await connect();
  const id = "id" in c ? c.id : "";
  let n = state.notes.find((n) => n.id === id);
  switch (c.type) {
    case "note.create": {
      const r = await write("/notes", {
        title: c.note.title,
        markdown: c.note.body,
        folder_id: c.note.folderId || root(c.note.section),
      });
      aliases.set(c.note.id, r.id);
      break;
    }
    case "note.content": {
      if (!n) throw Error("笔记不可用，草稿已保留");
      const database = await local;
      const tx = database.transaction(["outbox", "counters"], "readwrite");
      const epoch = c.libraryEpoch || n.libraryEpoch || boot.library_epoch;
      const key = epoch + ":" + writer + ":" + id;
      const seq =
        BigInt((await tx.objectStore("counters").get(key)) || "0") + 1n;
      const op = {
        operation_id: uid(),
        library_epoch: epoch,
        writer_id: writer,
        client_seq: String(seq),
        base_revision: String(n.revision),
        save_kind: c.manual ? "manual" : "auto",
        title: c.title,
        markdown: c.body,
      };
      await tx.objectStore("counters").put(String(seq), key);
      await tx
        .objectStore("outbox")
        .put({ ...op, note_id: id, created_at: Date.now() });
      await tx.done;
      await flush();
      const remaining = await database.get("outbox", op.operation_id);
      if (remaining)
        throw Error(remaining.blocked_reason || "修改已保存在浏览器，等待同步");
      break;
    }
    case "note.rename": {
      const current = await api(`/notes/${id}`);
      await write(
        `/notes/${id}/title`,
        { expected_revision: current.revision, title: c.title },
        "PUT",
      );
      break;
    }
    case "note.meta": {
      const patch = c.patch;
      for (const [field, value] of Object.entries(patch)) {
        n = await api("/notes/" + id);
        const expected_revision = String(n!.revision);
        if (field === "section") continue;
        if (field === "archivedAt")
          await write(
            `/notes/${id}/archive`,
            { expected_revision, value: !!value },
            "PUT",
          );
        if (field === "folderId")
          await write(`/notes/${id}/move`, {
            expected_revision,
            target_folder_id:
              value ||
              root(
                patch.section || state.notes.find((n) => n.id === id)!.section,
              ),
          });
        if (field === "favorite" || field === "pinned")
          await write(
            `/notes/${id}/${field === "pinned" ? "pin" : field}`,
            { expected_revision, value },
            "PUT",
          );
        if (field === "tags") {
          const ids = [];
          for (const name of value as string[]) {
            let t = tags.find((t) => t.name === name);
            if (!t) {
              t = { ...(await write("/tags", { name })), name };
              tags.push(t);
            }
            ids.push(t.id);
          }
          await write(
            `/notes/${id}/tags`,
            { expected_revision, tag_ids: ids },
            "PUT",
          );
        }
      }
      break;
    }
    case "folder.save": {
      const f = c.folder;
      const old = folderHeads.get(f.id);
      const parent = f.parentId || root(f.section);
      if (!old) {
        const r = await write("/folders", { parent_id: parent, name: f.name });
        aliases.set(f.id, r.id);
      } else {
        let rev = old.revision;
        if (old.name !== f.name) {
          const r = await write(
            `/folders/${f.id}/name`,
            { name: f.name, expected_revision: rev },
            "PUT",
          );
          rev = r.revision;
        }
        if (old.parent_id !== parent) {
          await connect();
          await write(`/folders/${f.id}/move`, {
            expected_revision: rev,
            expected_tree_revision: boot.tree_revision,
            target_parent_id: parent,
          });
        }
      }
      break;
    }
    case "note.delete":
    case "folder.delete": {
      const kind = c.type === "note.delete" ? "notes" : "folders";
      const current =
        kind === "notes" ? await api(`/notes/${id}`) : folderHeads.get(id);
      if (!current) throw Error("对象已变化，请刷新后重试");
      await write(`/${kind}/${id}/trash`, {
        expected_revision: String(current.revision),
      });
      break;
    }
    case "history.restore": {
      await flush();
      if (
        (await (await local).getAll("outbox")).some((op) => op.note_id === id)
      )
        throw Error("这篇笔记仍有待同步内容，请先取出或完成同步后再恢复历史");
      const current = await api("/notes/" + id);
      await write(`/notes/${id}/restore`, {
        version_id: c.versionId,
        current_revision: current.revision,
      });
      break;
    }
    case "asset.delete": {
      const a = state.assets.find((a) => a.id === id)!;
      const n = await api("/notes/" + a.noteId);
      await write(`/notes/${a.noteId}/assets/${id}/detach`, {
        expected_revision: n.revision,
      });
      break;
    }
    case "task.page": {
      if (state.taskPageChanged || state.taskCursor !== c.cursor)
        throw Error("列表已变化，请刷新后继续。");
      const page = await api(
        "/tasks?limit=100&cursor=" + encodeURIComponent(c.cursor),
      );
      if (
        state.taskPageChanged ||
        state.taskCursor !== c.cursor ||
        page.list_revision !== state.taskListRevision
      )
        throw Error("列表已变化，请刷新后继续。");
      const tasks = page.items.map(readTask);
      if (tasks.some((t: Task) => !sameScope(t.scope, state.taskScope)))
        throw Error("知识库已变化，请刷新。");
      const ids = new Set(state.tasks.map((t) => t.id));
      state = {
        ...state,
        tasks: [...state.tasks, ...tasks.filter((t: Task) => !ids.has(t.id))],
        taskCursor: page.next_cursor,
      };
      return state;
    }
    case "task.create":
    case "task.patch":
    case "task.complete": {
      const scope = c.type === "task.create" ? c.scope : c.task.scope;
      if (
        !sameScope(scope, boot) ||
        !sameScope(scope, state.taskScope) ||
        !boot.capabilities.edit_token_v1
      )
        throw Error("知识库或写入能力已变化，请保留输入并重新打开。");
      const row = await submitTask(c, api, () => {
        if (c.type === "task.patch") c.verifySelection?.(state);
      });
      if (refreshing) await refreshing;
      if (c.type === "task.create") aliases.set(c.task.id, row.id);
      if (!sameScope(scope, boot))
        throw Error("知识库已变化，请先核对原库回执。");
      state = mergeTask(state, row);
      if (c.type === "task.create" && state.taskTotal !== undefined)
        state.taskTotal++;
      await cacheHeaders(state, scope!.library_epoch).catch(() => {
        syncNotice = "事项写入已确认，本机缓存未更新。";
      });
      return state;
    }
    case "preferences":
      for (const [key, value] of Object.entries({
        version_limit: c.preferences.historyLimit,
        attachment_max_bytes: c.preferences.attachmentLimit * 1048576,
        timezone: c.preferences.timezone || "Asia/Shanghai",
        video_extensions: c.preferences.videoExtensions || [".mp4", ".webm"],
      })) {
        if (JSON.stringify(settings[key]?.value) === JSON.stringify(value))
          continue;
        await write(
          "/settings/" + key,
          { expected_revision: settings[key]?.revision || "0", value },
          "PUT",
        );
      }
      await (
        await local
      ).put(
        "state",
        {
          fontSize: c.preferences.fontSize,
          readingWidth: c.preferences.readingWidth,
          footnotes: c.preferences.footnotes,
          html: c.preferences.html,
          toc: c.preferences.toc || false,
        },
        "preferences",
      );
      break;
    default:
      throw Error("此功能尚未接入真实服务");
  }
  return c.type === "note.content" ? refreshNotes([c.id]) : loadServer();
}
let sending: Promise<number> | undefined;
export function flush() {
  if (sending) return sending;
  sending = (async () => {
    const db = await local;
    if (!(await db.count("outbox"))) return 0;
    await connect();
    let sent = 0;
    const token = uid();
    const tx = db.transaction("state", "readwrite");
    const lease = await tx.store.get("sender");
    if (lease && lease.until > Date.now()) {
      await tx.done;
      throw Error("另一页面正在同步，请稍后重试");
    }
    await tx.store.put({ token, until: Date.now() + 30000 }, "sender");
    await tx.done;
    try {
      const ops = (await db.getAll("outbox")).sort(
        (a, b) =>
          a.created_at - b.created_at ||
          Number(BigInt(a.client_seq) - BigInt(b.client_seq)),
      );
      for (const stored of ops) {
        if (stored.blocked_reason) continue;
        if (stored.library_epoch !== boot.library_epoch) {
          await db.put("outbox", {
            ...stored,
            blocked_reason: "知识库已恢复，旧草稿已隔离，请取出核对",
          });
          continue;
        }
        const identity = await api("/sync/entities?note_ids=" + stored.note_id);
        if (identity.items[0].state !== "active") {
          await db.put("outbox", {
            ...stored,
            blocked_reason: "笔记已删除，旧草稿已隔离，请取出核对",
          });
          continue;
        }
        const { note_id, created_at, blocked_reason, ...op } = stored;
        let result;
        try {
          result = await api(`/notes/${note_id}/content`, {
            method: "PUT",
            body: JSON.stringify(op),
          });
        } catch (e) {
          const error = e as Error & { status?: number };
          if ([404, 409, 410, 422].includes(error.status || 0)) {
            await db.put("outbox", {
              ...stored,
              blocked_reason: error.message,
            });
            continue;
          }
          throw e;
        }
        if (result.overwrote_newer_revision)
          syncNotice =
            "此保存覆盖了较新的服务端版本，请核对正文；其他页面也将收到更新。";
        const ack = db.transaction(["state", "outbox", "drafts"], "readwrite");
        const current = await ack.objectStore("state").get("sender");
        if (current?.token !== token) {
          await ack.done;
          throw Error("同步已由其他页面接管");
        }
        await ack.objectStore("outbox").delete(op.operation_id);
        const draftKey = op.library_epoch + ":" + op.writer_id + ":" + note_id;
        const draft = await ack.objectStore("drafts").get(draftKey);
        if (draft?.title === op.title && draft?.body === op.markdown)
          await ack.objectStore("drafts").delete(draftKey);
        await ack
          .objectStore("state")
          .put({ token, until: Date.now() + 30000 }, "sender");
        await ack.done;
        sent++;
      }
    } finally {
      const release = db.transaction("state", "readwrite");
      if ((await release.store.get("sender"))?.token === token)
        await release.store.delete("sender");
      await release.done;
    }
    return sent;
  })().finally(() => {
    sending = undefined;
  });
  return sending;
}
export async function pending() {
  return (await local).count("outbox");
}
export async function draftPut(
  id: string,
  title: string,
  body: string,
  epoch?: string,
) {
  if (!boot) boot = await (await local).get("state", "bootstrap");
  if (!boot) throw Error("无法确定知识库身份");
  await (
    await local
  ).put(
    "drafts",
    { title, body, updatedAt: Date.now() },
    (epoch || boot.library_epoch) + ":" + writer + ":" + id,
  );
}
export async function draftGet(id: string, epoch?: string) {
  if (!boot) boot = await (await local).get("state", "bootstrap");
  if (!boot) return undefined;
  epoch ||= boot.library_epoch;
  const db = await local;
  const own = await db.get("drafts", epoch + ":" + writer + ":" + id);
  if (own) return own;
  const tx = db.transaction("drafts");
  const keys = await tx.store.getAllKeys();
  const values = await tx.store.getAll();
  const recovered = values
    .filter(
      (_, i) =>
        String(keys[i]).startsWith(epoch + ":") &&
        String(keys[i]).endsWith(":" + id),
    )
    .filter(
      (d) =>
        !state?.notes.find((n) => n.id === id) ||
        d.updatedAt >
          Date.parse(state.notes.find((n) => n.id === id)!.updatedAt),
    )
    .sort((a, b) => b.updatedAt - a.updatedAt)[0];
  return recovered ? { ...recovered, recovered: true } : undefined;
}
export async function draftClear(id: string, epoch?: string) {
  if (boot)
    await (
      await local
    ).delete("drafts", (epoch || boot.library_epoch) + ":" + writer + ":" + id);
}
export async function exportLocalDrafts() {
  const db = await local;
  return {
    drafts: await listDrafts(),
    outbox: await db.getAll("outbox"),
  };
}
export async function listDrafts(): Promise<
  Array<{
    key: string;
    title: string;
    body: string;
    updatedAt: number;
    epoch: string;
    noteId: string;
  }>
> {
  const db = await local;
  const tx = db.transaction("drafts");
  const keys = await tx.store.getAllKeys();
  const values = await tx.store.getAll();
  return values
    .map((d, i) => ({
      ...d,
      key: String(keys[i]),
      epoch: String(keys[i]).split(":")[0],
      noteId: String(keys[i]).split(":").at(-1)!,
    }))
    .sort((a, b) => b.updatedAt - a.updatedAt);
}

let synchronizing:
  | Promise<{ data?: LibraryData; pending: number; message: string }>
  | undefined;
export function synchronize() {
  if (synchronizing) return synchronizing;
  synchronizing = (async () => {
    await connect();
    const epoch = boot.library_epoch;
    const db = await local;
    const saved = await db.get("state", "sync_cursor");
    let cursor = saved?.epoch === boot.library_epoch ? saved.cursor : "";
    let window = "";
    let changed = !state || !saved || saved.epoch !== boot.library_epoch;
    let full = changed;
    const affected = new Set<string>();
    const affectedTasks = new Set<string>();
    for (;;) {
      const p = new URLSearchParams({ limit: "100" });
      if (cursor) p.set("cursor", cursor);
      if (window) p.set("window_token", window);
      const page = await api("/sync/changes?" + p);
      changed ||= page.items.length > 0;
      for (const change of page.items) {
        if (change.entity_type === "task" && boot.capabilities.edit_token_v1)
          affectedTasks.add(change.entity_id);
        else if (change.entity_type === "note") affected.add(change.entity_id);
        else full = true;
      }
      cursor = page.next_cursor;
      window = page.window_token;
      if (!page.has_more) break;
    }
    for (const op of await db.getAll("outbox"))
      if (op.library_epoch === epoch) affected.add(op.note_id);
    const sent = await flush();
    if (affectedTasks.size && (affected.size || sent)) full = true;
    if (!full && affectedTasks.size) {
      for (const id of affectedTasks) {
        const row = await api("/tasks/" + encodeURIComponent(id));
        if (epoch !== boot.library_epoch || !sameScope(row, state.taskScope))
          throw Error("知识库已变化，请重新加载。");
        const current = state.tasks.find((t) => t.id === id);
        if (current && BigInt(current.revision!) >= BigInt(row.revision))
          continue;
        state = { ...mergeTask(state, row), taskCounts: undefined };
      }
      await cacheHeaders(state, epoch);
      changed = false;
    }
    const data =
      changed || sent
        ? full
          ? await loadServer()
          : boot.capabilities.lazy_notes
            ? await loadServer()
            : await refreshNotes([...affected])
        : undefined;
    if (!online || epoch !== boot.library_epoch)
      throw Error("连接或知识库已改变，稍后重新同步");
    await db.put("state", { epoch, cursor }, "sync_cursor");
    const count = await pending();
    return {
      data: data || state,
      pending: count,
      message: count ? "存在待同步或已隔离的内容，请检查本机草稿" : syncNotice,
    };
  })().finally(() => {
    synchronizing = undefined;
  });
  return synchronizing;
}

export type UploadOptions = {
  signal?: AbortSignal;
  onProgress?: (sent: number, total: number) => void;
};
function uploadBody(
  id: string,
  file: File,
  epoch: string,
  options: UploadOptions,
) {
  return new Promise<void>((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    const abort = () => xhr.abort();
    const finish = (error?: Error) => {
      options.signal?.removeEventListener("abort", abort);
      error ? reject(error) : resolve();
    };
    if (options.signal?.aborted)
      return reject(new DOMException("上传已取消", "AbortError"));
    xhr.open("PUT", `/api/v1/uploads/${id}/body`);
    xhr.timeout = 300000;
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
    xhr.setRequestHeader("X-Library-Epoch", epoch);
    xhr.setRequestHeader("X-CSRF-Token", boot.csrf_token);
    xhr.upload.onprogress = (event) =>
      options.onProgress?.(event.loaded, file.size);
    xhr.onerror = () => finish(Error("上传中断，请检查连接后重试"));
    xhr.ontimeout = () => finish(Error("上传超时，请重试"));
    xhr.onabort = () => finish(new DOMException("上传已取消", "AbortError"));
    xhr.onload = () => {
      try {
        const body = JSON.parse(xhr.responseText);
        if (xhr.status < 200 || xhr.status >= 300 || !body.data)
          throw Error(body.error?.message || "上传失败");
        finish();
      } catch (error) {
        finish(error instanceof Error ? error : Error("上传响应无效"));
      }
    };
    options.signal?.addEventListener("abort", abort, { once: true });
    xhr.send(file);
  });
}
export async function uploadServer(
  noteId: string,
  file: File,
  epoch?: string,
  options: UploadOptions = {},
) {
  if (!boot) await connect();
  if (options.signal?.aborted)
    throw new DOMException("上传已取消", "AbortError");
  const libraryEpoch = epoch || boot.library_epoch;
  const u = await write("/uploads", {
    library_epoch: libraryEpoch,
    note_id: noteId,
    category: file.type.startsWith("image/") ? "image" : "attachment",
    file_name: file.name,
    declared_mime: file.type || "application/octet-stream",
    expected_bytes: file.size,
  });
  let completed;
  try {
    await uploadBody(u.upload_id, file, libraryEpoch, options);
    if (options.signal?.aborted)
      throw new DOMException("上传已取消", "AbortError");
    completed = await write(`/uploads/${u.upload_id}/complete`, {
      library_epoch: libraryEpoch,
    });
  } catch (error) {
    await write(`/uploads/${u.upload_id}/cancel`, {
      library_epoch: libraryEpoch,
    }).catch(() => {});
    throw error;
  }
  return {
    ...(await loadServer()),
    uploadedAssetId: completed.asset_id as string,
  };
}

export async function searchServer(
  q: string,
  scope: string,
  tag: string,
  favorite: boolean,
  sort: string,
  signal: AbortSignal,
  days = "all",
  createdDays = "all",
) {
  const params = new URLSearchParams({
    q,
    limit: "100",
    sort: sort === "time" ? "updated_desc" : "relevance",
  });
  if (scope !== "all") {
    const section = boot.sections.find((r: any) => r.code === scope);
    params.set("scope_kind", section ? "section" : "folder");
    params.set(section ? "section_id" : "folder_id", section?.id || scope);
  }
  if (tag) {
    const t = tags.find((t) => t.name === tag);
    if (t) params.set("tag_ids", t.id);
  }
  if (favorite) params.set("favorite", "true");
  if (days !== "all")
    params.set(
      "updated_since",
      new Date(Date.now() - Number(days) * 86400000).toISOString(),
    );
  if (createdDays !== "all")
    params.set(
      "created_since",
      new Date(Date.now() - Number(createdDays) * 86400000).toISOString(),
    );
  const rows: any[] = [];
  let cursor = "";
  do {
    if (cursor) params.set("cursor", cursor);
    const r = await api("/search?" + params, { signal });
    rows.push(...r.items);
    cursor = r.next_cursor || "";
  } while (cursor);
  return rows.map((r) => ({
    id: r.note_id as string,
    excerpt: (r.snippets || [])
      .flatMap((s: any) => s.segments || [])
      .map((s: any) => s.text || "")
      .join("\n") as string,
  }));
}
export async function selectedProvider() {
  const id = localStorage.getItem("gulunote.provider");
  if (!id) throw Error("请先在当前页面选择服务商；未配置时到设置添加。");
  return id;
}
export async function waitAI(
  id: string,
  signal?: AbortSignal,
  onProgress?: (r: any) => void,
) {
  try {
    const deadline = Date.now() + 300000;
    while (Date.now() < deadline) {
      if (signal?.aborted) throw new DOMException("已取消", "AbortError");
      const r = await api("/ai/requests/" + id, { signal });
      onProgress?.(r);
      if (r.state === "completed") return r;
      if (!["queued", "generating"].includes(r.state))
        throw Error(aiErrorMessage(r.error || r.result_json?.error || r.state));
      await new Promise((r) => setTimeout(r, 700));
    }
    throw Error("等待模型结果超时，可稍后在后台任务查看");
  } catch (e) {
    if (signal?.aborted)
      await write("/ai/requests/" + id + "/cancel").catch(() => {});
    throw e;
  }
}
export async function askServer(
  question: string,
  scope: string | string[],
  signal: AbortSignal,
  onProgress?: (r: any) => void,
  includeArchived = false,
  sessionId?: string,
  options: import("./types").QuestionOptions = {},
) {
  const section = boot.sections.find((r: any) => r.code === scope);
  const selected = Array.isArray(scope)
    ? { kind: "selected_notes", note_ids: [...new Set(scope)].sort() }
    : scope === "all"
      ? { kind: "all" }
      : section
        ? { kind: "section", section_id: section.id }
        : state.notes.some((n) => n.id === scope)
          ? { kind: "selected_notes", note_ids: [scope] }
          : { kind: "folder", folder_id: scope };
  const scopeValue = {
    ...selected,
    include_archived: includeArchived,
    ...(options.includeTasks ? { include_tasks: true } : {}),
    ...(options.pdfIds?.length ? { pdf_asset_ids: options.pdfIds } : {}),
  };
  const providerId = options.providerId || (await selectedProvider());
  const provider = (await api("/providers")).items.find(
    (p: any) => p.id === providerId,
  );
  if (!provider) throw Error("所选服务商已删除，请重新选择");
  if (
    options.providerRevision &&
    String(provider.revision) !== options.providerRevision
  )
    throw Error("当前账号配置已变化，请刷新并开始新对话。");
  const key = JSON.stringify([
    boot.library_epoch,
    providerId,
    provider.revision,
    scopeValue,
    options.workflow || "general",
    options.mode || "basic",
  ]);
  if (!conversation) {
    try {
      conversation =
        JSON.parse(sessionStorage.getItem("gulunote.conversation") || "null") ||
        undefined;
    } catch {}
  }
  if (conversation?.key !== key) conversation = undefined;
  const r = await writeRecoverable(
    "/ai/questions",
    {
      question,
      workflow: options.workflow || "general",
      mode: options.mode || "basic",
      scope: scopeValue,
      provider_id: providerId,
      expected_provider_revision: String(provider.revision),
      ...(sessionId
        ? { session_id: sessionId }
        : conversation
          ? { session_id: conversation.id }
          : {}),
    },
    key,
  );
  conversation = { key, id: r.session_id };
  try {
    sessionStorage.setItem(
      "gulunote.conversation",
      JSON.stringify(conversation),
    );
  } catch {}
  const result = await waitAI(r.request_id, signal, onProgress);
  return {
    context: result.context_summary,
    requestId: result.id,
    sessionId: result.session_id,
    text: result.result_json.answer,
    mock: result.result_json.mock,
    agentSteps: result.result_json.agent_steps?.length,
    evidence: result.evidence
      .filter((e: any) => result.result_json.citations.includes(e.evidence_id))
      .map((e: any) => ({
        id: e.evidence_id,
        noteId: e.note_id || "",
        sourceKind: e.source_kind,
        metadata: e.metadata_json || undefined,
        assetId: e.source_kind === "pdf" ? e.source_id : undefined,
        taskId: e.source_kind === "task" ? e.source_id : undefined,
        page: e.source_kind === "pdf" ? Number(e.anchor) : undefined,
        title: e.title,
        path: e.path_json.join(" / "),
        quote: e.excerpt,
        revision: e.source_revision,
      })),
  };
}
let conversation: { key: string; id: string } | undefined;
export const resetConversation = () => {
  conversation = undefined;
  try {
    sessionStorage.removeItem("gulunote.conversation");
  } catch {}
};
export async function exportFolderServer(id: string) {
  const r = await write("/exports", {
    kind: "folder_zip",
    target_ids: [id],
    include_assets: true,
  });
  return downloadExport(await waitExport(r), "GuLuNote-folder.zip");
}
function downloadExport(url: string, name: string) {
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  document.body.append(link);
  link.click();
  link.remove();
  return url;
}
export async function exportServer(id: string, pdf = false) {
  const r = await write("/exports", {
    kind: pdf ? "note_pdf" : "note_markdown",
    target_ids: [id],
    include_assets: true,
  });
  const url = await waitExport(r);
  return downloadExport(
    url,
    pdf ? "GuLuNote-export.pdf" : "GuLuNote-export.zip",
  );
}
async function waitExport(r: { job_id: string; transfer_id: string }) {
  const deadline = Date.now() + 120000;
  while (Date.now() < deadline) {
    const j = await api("/jobs/" + r.job_id);
    if (j.state === "succeeded") {
      return "/api/v1/transfers/" + r.transfer_id + "/download";
    }
    if (["failed", "cancelled", "needs_confirmation"].includes(j.state))
      throw Error(j.last_error || "导出失败");
    await new Promise((r) => setTimeout(r, 700));
  }
  throw Error("导出仍在后台处理，请在后台任务完成后下载");
}

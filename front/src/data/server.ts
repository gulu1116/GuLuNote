import { submit } from "./requests";
import {
  bodyIndex,
  checkListing,
  openBranch,
  publish,
  readAsset,
  readBodies,
  readFolder,
  readNote,
  state,
} from "./listing";
import {
  api,
  boot,
  connect,
  connection,
  libraryScope,
  restoreSession,
} from "./session";
import { mergeTask, readTask } from "./tasks";
import { checkScope, sameScope } from "./operations";
import { readFeatures } from "./features";
import { readDevice } from "./device-settings";
import {
  persist,
  requireReceipt,
  acknowledge,
  type EditSession,
  type Input,
  type Origin,
} from "./edit-session";
import { isNetworkError } from "../lib/network-errors";
import { sanitizeKnowledgeCache } from "../lib/knowledge-cache";
import {
  local,
  migrateCache,
  rememberBodies,
  SnapshotChanged,
  sharedCursor,
  invalidateCursor,
  groupBodies,
  pinBundle,
  offlineBody,
  cacheMatches,
  type OfflinePin,
} from "./note-cache";
import { descendants } from "../lib/domain";
import {
  defaultPreferences,
  type LibraryData,
  type Note,
  type Folder,
  type Section,
  uid,
} from "./types";
export const hydrated = new Set<string>();
export let settings: Record<string, { revision: string }> = {};
// A different document can commit its cursor without updating this module.
let applied: { library: string; epoch: string; cursor: string } | undefined;
let listingGeneration = 0;
export let refreshing: Promise<LibraryData> | undefined;
// Browsers clone sessionStorage when duplicating a tab. Each document needs its
// own writer identity; older drafts remain available through explicit recovery.
const writer = uid();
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
function restoreLibrary(cached: { data: LibraryData; epoch: string; cursor?: string }) {
  publish({ ...cached.data, listingGeneration: undefined });
  applied = {
    library: boot.library_id,
    epoch: cached.epoch,
    cursor: cached.cursor || "",
  };
  connection.online = false;
  connection.notice = "当前使用浏览器缓存，修改将在连接恢复后同步";
  return state;
}

export function loadServer(): Promise<LibraryData> {
  if (!refreshing)
    refreshing = fetchServer()
      // 后台同步可能在全量读取期间推进水位。与 synchronize 一样按新水位重读一次，
      // 已成功的操作不再被误报为失败；再次冲突时仍如实报告。
      .catch((error) => {
        if (error instanceof SnapshotChanged) return fetchServer();
        throw error;
      })
      .catch(async (error) => {
        // A connection can fail after bootstrap too. Only reuse this library's cache.
        const cached = isNetworkError(error) ? await migrateCache() : undefined;
        if (!cached || cached.epoch !== boot?.library_epoch) throw error;
        return restoreLibrary(cached);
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
    restoreSession({
      ...(await db.get("state", "bootstrap")),
      library_epoch: cached.epoch,
    });
    return restoreLibrary(cached);
  }
  const scope = boot;
  const roots = boot.sections;
  const epoch = boot.library_epoch,
    library = boot.library_id;
  const prior = await sharedCursor(epoch);
  const bodies: Pick<LibraryData, "notes" | "assets" | "versions"> = {
    notes: [],
    assets: [],
    versions: [],
  };
  const partial =
    boot.capabilities.lazy_notes && boot.capabilities.note_recovery_v1;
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
    catalog = await api(
      partial ? "/sync/catalog?partial=true" : "/sync/catalog",
    );
    if (partial) checkListing(catalog, boot);
    for (const f of catalog.folders) {
      nextFolders.set(f.id, f);
      fs.push(readFolder(f, roots, epoch, boot.tree_revision));
    }
    nextTags = catalog.tags;
  } else {
    for (const r of roots)
      await walk(r.root_folder_id, r.code, r.root_folder_id);
    nextTags = (await api("/tags")).items;
  }
  const pins = await offlinePins();
  const pinned = new Set<string>();
  const basePath = boot.capabilities.lifecycle
    ? "/notes?include_archived=true"
    : "/notes";
  let headers: any[];
  if (partial) {
    const query = basePath + (basePath.includes("?") ? "&" : "?");
    const first = await api(query + "limit=30");
    checkListing(first, boot);
    const byId = new Map<string, any>();
    for (const h of first.items) byId.set(h.id, h);
    if (hydrated.size) {
      const extra = await api(
        query + "limit=50&note_ids=" + [...hydrated].slice(-50).join(","),
      );
      checkListing(extra, boot);
      for (const h of extra.items) byId.set(h.id, h);
    }
    for (const pin of pins) {
      const section = roots.find((r: any) => r.code === pin.section);
      if (!section) continue;
      for (const h of await all(
        query +
          "section_id=" +
          section.id +
          (pin.folderId ? "&under=" + encodeURIComponent(pin.folderId) : ""),
      )) {
        pinned.add(h.id);
        byId.set(h.id, h);
      }
    }
    headers = [...byId.values()];
  } else {
    headers = await all(basePath);
    if (pins.length) {
      const sections = new Set(pins.filter((p) => !p.folderId).map((p) => p.section));
      const folders = descendants(fs, pins.flatMap((p) => p.folderId ? [p.folderId] : []));
      for (const r of roots) if (sections.has(r.code)) folders.add(r.root_folder_id);
      for (const f of fs) if (sections.has(f.section)) folders.add(f.id);
      for (const h of headers) if (folders.has(h.folder_id)) pinned.add(h.id);
    }
  }
  const directory = { roots, folders: nextFolders };
  const keepLoaded = new Set(hydrated);
  const previousMap = new Map(state?.notes.map((n) => [n.id, n]));
  const index = await bodyIndex(epoch);
  const { notes: ns, versions: vs, assets } = boot.capabilities.lazy_notes
    ? {
        notes: headers.map((h) => readNote(h, "header", directory, epoch)),
        versions: [],
        assets: (catalog.assets as any[]).map(readAsset),
      }
    : await readBodies(headers.map((h) => h.id), epoch, directory);
  if (boot.capabilities.lazy_notes) {
    for (const [position, n] of ns.entries()) {
      n.excerpt ||= "";
      n.cached = cacheMatches(n, index[n.id]);
      const candidate = previousMap.get(n.id);
      const previous =
        candidate &&
        candidate.libraryEpoch === epoch &&
        candidate.bodyLoaded !== false
          ? candidate
          : undefined;
      if (pinned.has(n.id)) {
        // Reuse the same package a cold open would accept. A previously
        // loaded row can have a stale grant even at an identical revision.
        if (previous) keepLoaded.add(n.id);
        const saved = n.cached ? await pinBundle(n, scope) : undefined;
        n.cached = !!saved;
        if (saved && keepLoaded.has(n.id)) {
          ns[position] = { ...saved.note, cached: true };
          if (partial) assets.push(...saved.assets);
          vs.push(...saved.versions);
        }
        continue;
      }
      if (
        previous &&
        previous.contentHash === n.contentHash &&
        previous.revision === n.revision
      ) {
        n.origin = previous.origin;
        n.treeRevision = previous.treeRevision;
        n.tagIds = previous.tagIds;
        n.tags = previous.tags;
        n.body = previous.body;
        n.bodyLoaded = true;
        if (partial)
          assets.push(...state.assets.filter((a) => a.noteId === n.id));
        vs.push(...state.versions.filter((v) => v.noteId === n.id));
      }
    }
  }
  const needed = new Map<string, number>();
  if (boot.capabilities.lazy_notes)
    ns.forEach((n, i) => {
      if (
        (pinned.has(n.id) && !n.cached) ||
        (hydrated.has(n.id) && n.bodyLoaded === false)
      )
        needed.set(n.id, i);
    });
  const ids = [...needed.keys()];
  for (let offset = 0; offset < ids.length; offset += 8) {
    const requested = ids.slice(offset, offset + 8);
    const repair = await readBodies(requested, epoch, directory);
    const { notes: loaded, versions, assets: aa } = repair;
    const incomplete = "未取回全部同修订正文，请重新固定离线缓存";
    if (loaded.length !== requested.length) throw Error(incomplete);
    const bundleFor = groupBodies(repair);
    const received = new Map(loaded.map((row) => [row.id, bundleFor(row)]));
    for (const id of requested) {
      const header = ns[needed.get(id)!];
      const bundle = received.get(id);
      if (
        !bundle ||
        !(pinned.has(id)
          ? await pinBundle(header, scope, bundle)
          : completeBody(bundle.note, header, boot))
      )
        throw Error(incomplete);
    }
    bodies.notes.push(...loaded);
    bodies.assets.push(...aa);
    bodies.versions.push(...versions);
    for (const { note, assets: files, versions: history } of received.values()) {
      const at = needed.get(note.id)!;
      if (keepLoaded.has(note.id)) {
        ns[at] = note;
        if (partial) assets.push(...files);
        vs.push(...history);
      } else ns[at].cached = true;
    }
  }
  // 目录已给出同步起点。并行读取独立数据，仍在写入缓存前复核资料库世代。
  const [taskPage, nextSettings, device] = await Promise.all([
    api("/tasks?limit=100"),
    api("/settings"),
    readDevice(),
  ]);
  const tasks = taskPage.items.map(readTask);
  const taskScope = { library_id: library, library_epoch: epoch };
  const settingsRevision = Object.values(
    nextSettings as Record<string, { revision: string }>,
  )
    .reduce((n, v) => n + BigInt(v.revision), 0n)
    .toString();
  const nextState = {
    listingGeneration: partial ? ++listingGeneration : undefined,
    openedBranches: catalog?.opened,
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
      ...device,
      settingsRevision,
      settingsScope: libraryScope(),
      retentionDays: nextSettings.trash_retention_days?.value ?? 0,
      ...readFeatures(nextSettings),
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
  if (
    boot.library_id !== library ||
    (catalog?.library_epoch && catalog.library_epoch !== epoch)
  )
    throw Error("目录世代已改变");
  if (
    pinned.size &&
    (scope.authorization_version !== boot.authorization_version ||
      scope.capabilities.note_recovery_v1 !==
        boot.capabilities.note_recovery_v1)
  )
    throw Error("固定期间授权已变化，请重新核对离线缓存");
  const start = prior || catalog?.start_cursor || "";
  await rememberBodies(
    boot.capabilities.lazy_notes ? bodies : nextState,
    epoch,
    {
      library,
      prior,
      cursor: !prior ? start : undefined,
      data: nextState,
      partial,
      prune: !partial,
    },
  );
  applied = { epoch, library, cursor: start };
  settings = nextSettings;
  publish(nextState, { folders: nextFolders, tags: nextTags });
  sanitizeKnowledgeCache(state, epoch);
  return state;
}

type WindowCommit = {
  mergeTasks?: (data: LibraryData) => LibraryData;
  tree?: boolean;
  cursor: string;
  prior: string;
  library: string;
  epoch: string;
};
export async function refreshNotes(
  ids: string[],
  window?: WindowCommit,
  creation?: Origin,
) {
  if (!state) {
    const loaded = await loadServer();
    if (!creation) return loaded;
  }
  const epoch = boot.library_epoch;
  const library = boot.library_id;
  let expected = window?.prior ?? (await sharedCursor(epoch));
  if (!window && !synchronizing && applied?.cursor !== expected) {
    await synchronize();
    expected = await sharedCursor(epoch);
    if (
      applied?.cursor !== expected ||
      boot.library_epoch !== epoch ||
      boot.library_id !== library
    )
      throw new SnapshotChanged("同步水位已变化，请重试");
  }
  const previous = new Map(state.notes.map((n) => [n.id, n]));
  const unique = [...new Set(ids)];
  const { notes, versions, assets } = await readBodies(unique, epoch);
  // A creation may complete only on an actual read of that ID. Never infer
  // visibility from an old header, an empty response or an offline snapshot.
  if (
    creation &&
    (notes.length !== 1 ||
      notes[0].id !== ids[0] ||
      !completeBody(notes[0], notes[0], creation) ||
      notes[0].origin?.authorization_version !== creation.authorization_version)
  )
    throw Error("无法核对新笔记的在线读取结果");
  const received = new Map(notes.map((n) => [n.id, n]));
  const missing = unique.filter((id) => !received.has(id));
  const removed: string[] = [];
  for (let i = 0; i < missing.length; i += 100) {
    const part = missing.slice(i, i + 100);
    const checked = await api(
      "/sync/entities?note_ids=" + part.map(encodeURIComponent).join(","),
    );
    for (const id of part) {
      if (!checked.items.some((r: any) => r.id === id && r.state === "deleted"))
        throw Error("部分正文尚未取回，稍后重新同步");
      removed.push(id);
    }
  }
  const current = await connect();
  if (creation) checkScope(current, creation);
  if (
    current.library_epoch !== epoch ||
    current.library_id !== library ||
    (window && (window.epoch !== epoch || window.library !== library))
  )
    throw Error("知识库已切换，请重新加载；没有应用旧正文。");
  const visible = new Map(state.notes.map((n) => [n.id, n]));
  const selected = new Set<string>();
  for (const id of unique) {
    const incoming = received.get(id),
      latest = visible.get(id);
    if (!incoming) {
      if (latest !== previous.get(id))
        throw Error("笔记状态已变化，请重新同步");
    } else {
      if (
        !incoming.origin ||
        incoming.origin.library_id !== library ||
        incoming.origin.library_epoch !== epoch
      )
        throw Error("缺少同版正文凭据，请重新同步");
      if (!latest && previous.has(id))
        throw Error("笔记状态已变化，请重新同步");
      if (
        latest &&
        (BigInt(latest.revision) > BigInt(incoming.revision) ||
          (latest !== previous.get(id) &&
            latest.bodyLoaded !== false &&
            latest.origin &&
            latest.revision === incoming.revision))
      ) {
        if (latest.bodyLoaded === false || !latest.origin)
          throw Error("已有更新的笔记，请重新同步");
        continue;
      }
    }
    selected.add(id);
  }
  const patch = {
    notes: notes.filter((n) => selected.has(n.id)),
    versions: versions.filter((v) => selected.has(v.noteId)),
    assets: assets.filter((a) => selected.has(a.noteId)),
  };
  let cached = true;
  try {
    await rememberBodies(patch, epoch, {
      data: state,
      removed,
      library,
      cursor: window?.cursor,
      prior: expected,
      patch: true,
      covered: window
        ? unique.filter((id) => !selected.has(id)).map((id) => visible.get(id)!)
        : [],
      tree: window?.tree,
      mergeTasks: window?.mergeTasks,
    });
  } catch (e) {
    if (e instanceof SnapshotChanged) throw e;
    connection.notice =
      "正文已从服务读取，但浏览器缓存写入失败；请先不要离线，检查可用存储空间。";
    if (window) throw e;
    cached = false;
  }
  if (boot.library_epoch !== epoch || boot.library_id !== library)
    throw Error("知识库已切换，请重新读取");
  // Loading the body of an unchanged row must not reset paging or scroll.
  const listingChanged =
    window?.tree ||
    removed.length > 0 ||
    patch.notes.some((n) => visible.get(n.id)?.revision !== n.revision);
  // No uncommitted window may become the module's visible state.
  publish({
    ...(window?.mergeTasks?.(state) ?? state),
    listingGeneration:
      state.listingGeneration && listingChanged
        ? ++listingGeneration
        : state.listingGeneration,
    notes: [
      ...state.notes.filter((n) => !selected.has(n.id)),
      ...patch.notes.map((n) => ({ ...n, cached })),
    ],
    versions: [
      ...state.versions.filter((v) => !selected.has(v.noteId)),
      ...patch.versions,
    ],
    assets: [
      ...state.assets.filter((a) => !selected.has(a.noteId)),
      ...patch.assets,
    ],
  });
  if (window) applied = { library, epoch, cursor: window.cursor };
  return state;
}

// 后台同步可能在读回时推进缓存。只重读同一篇笔记，不重放创建请求。
export async function readBackNote(id: string, creation?: Origin) {
  try {
    return await refreshNotes([id], undefined, creation);
  } catch (error) {
    if (!(error instanceof SnapshotChanged)) throw error;
    await synchronize();
    if (creation) checkScope(boot, creation);
    return refreshNotes([id], undefined, creation);
  }
}

export async function ensureServerNote(
  id: string,
  force = false,
): Promise<LibraryData> {
  if (refreshing) await refreshing;
  const note = state?.notes.find((n) => n.id === id);
  if (!note && !state?.listingGeneration) throw Error("这篇笔记不存在或已删除");
  hydrated.delete(id);
  hydrated.add(id);
  while (hydrated.size > 12) {
    const evicted = hydrated.values().next().value!;
    hydrated.delete(evicted);
    publish({
      ...state,
      notes: state.notes.map((n) =>
        n.id === evicted ? { ...n, body: "", bodyLoaded: false } : n,
      ),
      versions: state.versions.filter((v) => v.noteId !== evicted),
    });
  }
  if (!force && note && note.bodyLoaded !== false && note.origin) return state;
  try {
    const result = await readBackNote(id);
    if (!result.notes.some((n) => n.id === id && n.bodyLoaded !== false))
      throw Error("正文当前无法读取，请刷新目录核对");
    return result;
  } catch (e) {
    if (!note) throw e;
    const scope = boot;
    const saved = isNetworkError(e)
      ? await offlineBody(note, scope)
      : undefined;
    if (
      !saved ||
      boot.library_id !== scope.library_id ||
      boot.library_epoch !== scope.library_epoch ||
      boot.authorization_version !== scope.authorization_version ||
      state.notes.find((n) => n.id === id) !== note
    )
      throw Error("当前版本的正文尚未缓存，请联网后打开；没有写入空白内容。");
    return publish({
      ...state,
      notes: state.notes.map((n) =>
        n.id === id ? { ...saved.note, bodyLoaded: true, cached: true } : n,
      ),
      versions: [
        ...state.versions.filter((v) => v.noteId !== id),
        ...saved.versions,
      ],
      assets: saved.assets.length
        ? [...state.assets.filter((a) => a.noteId !== id), ...saved.assets]
        : state.assets,
    });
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
    // An earlier listing may already have read the old pin set.
    if (refreshing) await refreshing;
    const data = await loadServer();
    if (!connection.online) throw Error("缓存尚未完成，连接已中断。请联网后重试。");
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
export function saveContent(session: EditSession, input: Input, manual: boolean) {
  const saved = persist(session, input, manual);
  const { seq, noteId } = session;
  return saved.then(async (id) => {
    const db = await local;
    if (sending) await sending;
    if (await db.get("outbox", id!)) await flush();
    const remaining = await db.get("outbox", id!);
    if (remaining)
      throw Error(remaining.blocked_reason || "请先处理前一笔未确认的保存");
    await requireReceipt(session, id!, seq);
    return refreshNotes([noteId]);
  });
}

let sending: Promise<number> | undefined;
export function flush() {
  if (sending) return sending;
  sending = sendAll().finally(() => {
    sending = undefined;
  });
  return sending;
}
async function sendAll() {
  const db = await local;
  if (!(await db.count("outbox"))) return 0;
  const token = uid();
  let sent = 0;
  const keys = (await db.getAll("outbox"))
    .sort(
      (a, b) =>
        a.created_at - b.created_at ||
        Number(a.body?.client_seq) - Number(b.body?.client_seq),
    )
    .map((op) => op.operation_id);
  try {
    for (const id of keys) {
      const boot = await connect();
      const tx = db.transaction(["state", "outbox"], "readwrite");
      const state = tx.objectStore("state"),
        queue = tx.objectStore("outbox");
      const stored = await queue.get(id);
      if (!stored || stored.blocked_reason) continue;
      if (stored.after) {
        const parent = await queue.get(stored.after);
        if (
          !parent ||
          parent.key !== stored.key ||
          parent.note_id !== stored.note_id ||
          parent.body?.writer_id !== stored.body?.writer_id ||
          !(Number(parent.body?.client_seq) < Number(stored.body?.client_seq))
        ) {
          await queue.put({
            ...stored,
            blocked_reason: "前序保存已断开，请核对草稿",
          });
          await tx.done;
        }
        continue;
      }
      const lease = await state.get("sender");
      if (lease && lease.token !== token && lease.until > Date.now())
        throw Error("另一页面正在同步");
      try {
        checkScope(boot, stored.body);
        if (
          !stored.body?.edit_token ||
          !stored.body.base_content_hash ||
          stored.key !==
            [
              stored.body.library_epoch,
              stored.body.writer_id,
              stored.note_id,
            ].join(":") ||
          stored.body.operation_id !== id
        )
          throw Error("旧草稿已隔离");
      } catch (e) {
        await queue.put({ ...stored, blocked_reason: (e as Error).message });
        await tx.done;
        continue;
      }
      await state.put({ token, until: Date.now() + 90000 }, "sender");
      await queue.put({ ...stored, sent: true });
      await tx.done;
      try {
        const result = await submit(
          "/notes/" + stored.note_id + "/content",
          "PUT",
          stored.body,
          stored.sent,
        );
        await acknowledge(stored, result, token);
        sent++;
      } catch (e) {
        const error = e as Error & { status?: number };
        if (![403, 404, 409, 410, 422].includes(error.status || 0)) throw e;
        const block = db.transaction(["state", "outbox"], "readwrite");
        if (
          (await block.objectStore("state").get("sender"))?.token === token &&
          (await block.objectStore("outbox").get(id))
        )
          await block.objectStore("outbox").put({
            ...stored,
            sent: true,
            rejected:
              !stored.sent && [409, 410, 422].includes(error.status || 0),
            blocked_reason: error.message,
          });
        await block.done;
      }
    }
    return sent;
  } finally {
    const release = db.transaction("state", "readwrite");
    if ((await release.store.get("sender"))?.token === token)
      await release.store.delete("sender");
    await release.done;
  }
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
  if (!boot) restoreSession(await (await local).get("state", "bootstrap"));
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
  if (!boot) restoreSession(await (await local).get("state", "bootstrap"));
  if (!boot) return undefined;
  epoch ||= boot.library_epoch;
  const db = await local;
  const own = await db.get("drafts", epoch + ":" + writer + ":" + id);
  if (own) return { ...own, key: epoch + ":" + writer + ":" + id };
  const tx = db.transaction("drafts");
  const keys = await tx.store.getAllKeys();
  const values = await tx.store.getAll();
  const recovered = values
    .map((d, i) => ({ ...d, key: String(keys[i]) }))
    .filter(
      (_, i) =>
        String(keys[i]).startsWith(epoch + ":") &&
        String(keys[i]).endsWith(":" + id) &&
        (!values[i].origin?.library_id ||
          values[i].origin.library_id === boot.library_id),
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
    seq?: number;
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
  synchronizing = synchronizeOnce()
    .catch((error) => {
      if (!(error instanceof SnapshotChanged)) throw error;
      return synchronizeOnce();
    })
    .finally(() => {
      synchronizing = undefined;
    });
  return synchronizing;
}
async function synchronizeOnce() {
  await connect();
  const epoch = boot.library_epoch;
  const db = await local;
  const library = boot.library_id;
  if (!state || refreshing) await loadServer();
  if (!applied || applied.library !== library || applied.epoch !== epoch)
    await loadServer();
  if (
    !applied ||
    applied.library !== library ||
    applied.epoch !== epoch ||
    !connection.online
  )
    throw Error("知识库已切换，请重新读取");
  const prior = await sharedCursor(epoch);
  // prior is only the transaction compare-and-set guard. Always query
  // from this document's last applied window, even after another tab won.
  const initial = applied.cursor;
  let cursor = initial;
  let window = "";
  let changed = !cursor;
  let full = changed,
    tree = false;
  const affected = new Set<string>();
  const affectedTasks = new Set<string>();
  for (;;) {
    const p = new URLSearchParams({ limit: "100" });
    if (cursor) p.set("cursor", cursor);
    if (window) p.set("window_token", window);
    let page;
    try {
      page = await api("/sync/changes?" + p);
    } catch (error) {
      if (
        ![
          "RESYNC_REQUIRED",
          "INVALID_CURSOR",
          "LIBRARY_EPOCH_CHANGED",
        ].includes((error as any).code)
      )
        throw error;
      await invalidateCursor(epoch, initial);
      const data = await loadServer();
      if (!connection.online) throw error;

      return {
        data,
        pending: await pending(),
        message: "同步窗口已更新，已重新读取目录并保留本机草稿",
      };
    }
    changed ||= page.items.length > 0;
    for (const change of page.items) {
      if (change.entity_type === "task" && boot.capabilities.edit_token_v1)
        affectedTasks.add(change.entity_id);
      else if (change.entity_type === "note") affected.add(change.entity_id);
      else if (change.entity_type === "folder" && state.listingGeneration) {
        tree = true;
        if (change.action === "scope_invalidated") {
          const subtree = descendants(state.folders, change.entity_id);
          for (const n of state.notes)
            if (n.folderId && subtree.has(n.folderId) && n.bodyLoaded !== false)
              affected.add(n.id);
        }
      } else full = true;
    }
    cursor = page.next_cursor;
    window = page.window_token;
    if (!page.has_more) break;
  }
  for (const op of await db.getAll("outbox"))
    if (op.library_epoch === epoch) affected.add(op.note_id);
  const sent = await flush();
  if (!connection.online || epoch !== boot.library_epoch || library !== boot.library_id)
    throw Error("连接或知识库已改变，稍后重新同步");
  if (changed || sent) {
    if (full) await loadServer();
    else if (tree) await openBranch("");
    if (!connection.online || epoch !== boot.library_epoch || library !== boot.library_id)
      throw Error("知识库已切换，请重新同步");
    const savedNow = await db.get("state", "sync_cursor");
    if (!prior && savedNow?.epoch === epoch && savedNow.cursor) {
      if (applied.cursor !== savedNow.cursor)
        throw new SnapshotChanged("同步水位已变化");
      return { data: state, pending: await pending(), message: connection.notice };
    }
    const updates: { id: string; revision: string }[] = [];
    for (const id of affectedTasks) {
      const row = await api("/tasks/" + encodeURIComponent(id));
      if (
        row.id !== id ||
        !sameScope(row, { library_id: library, library_epoch: epoch })
      )
        throw Error("知识库已变化，请重新加载。");
      updates.push(row);
    }
    const mergeTasks = (data: LibraryData) => {
      for (const row of updates) {
        const current = data.tasks.find((t) => t.id === row.id);
        if (current && BigInt(current.revision!) >= BigInt(row.revision))
          continue;
        data = mergeTask(data, row);
      }
      return data;
    };
    await refreshNotes([...affected], {
      cursor,
      prior,
      library,
      epoch,
      tree,
      mergeTasks: updates.length ? mergeTasks : undefined,
    });
  } else if ((await sharedCursor(epoch)) !== prior)
    throw new SnapshotChanged("同步水位已变化");
  const data = state;
  const count = await pending();
  return {
    data: data || state,
    pending: count,
    message: count ? "存在待同步或已隔离的内容，请检查本机草稿" : connection.notice,
  };
}

function completeBody(body: Note, header: Note, origin: any) {
  return (
    body.id === header.id &&
    body.title === header.title &&
    body.bodyLoaded !== false &&
    typeof body.body === "string" &&
    body.origin?.library_epoch === origin.library_epoch &&
    body.origin?.library_id === origin.library_id &&
    body.origin?.base_revision === String(header.revision) &&
    body.origin.base_content_hash === header.contentHash &&
    body.revision === header.revision &&
    body.contentHash === header.contentHash
  );
}

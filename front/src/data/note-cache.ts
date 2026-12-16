import { openDB } from "idb";
import { type LibraryData, type Note } from "./types";
export const local = openDB("gulunote-server-v1", 3, {
  upgrade(db) {
    if (!db.objectStoreNames.contains("state")) db.createObjectStore("state");
    if (!db.objectStoreNames.contains("outbox"))
      db.createObjectStore("outbox", { keyPath: "operation_id" });
    if (!db.objectStoreNames.contains("counters"))
      db.createObjectStore("counters");
    if (!db.objectStoreNames.contains("drafts")) db.createObjectStore("drafts");
    if (!db.objectStoreNames.contains("bodies")) db.createObjectStore("bodies");
  },
});
export type BodyIndex = Record<string, { revision: string; hash?: string }>;
export type OfflinePin = { section: string; folderId: string | null };
export const cacheMatches = (
  n: Note,
  h?: { revision: string; hash?: string },
) =>
  !!h &&
  h.revision === String(n.revision) &&
  !!n.contentHash &&
  h.hash === n.contentHash;

type CacheData = Pick<LibraryData, "notes" | "versions" | "assets">;
type BodyBundle = Pick<CacheData, "versions" | "assets"> & { note: Note };

// A newer single-note read can cover an older window only if that exact
// server version, including its original edit proof, is still readable.
function coversWindow(
  bundle: BodyBundle | undefined,
  visible: Note,
  boot:
    | {
        library_id: string;
        library_epoch: string;
        authorization_version: string;
      }
    | undefined,
) {
  const body = bundle?.note,
    proof = body?.origin;
  if (!boot || !body || !proof || !visible.origin) return false;
  return (
    body.id === visible.id &&
    body.libraryEpoch === boot.library_epoch &&
    body.bodyLoaded === true &&
    typeof body.body === "string" &&
    body.body === visible.body &&
    body.title === visible.title &&
    body.revision === visible.revision &&
    body.contentHash === visible.contentHash &&
    proof.library_id === boot.library_id &&
    proof.library_epoch === boot.library_epoch &&
    !!boot.authorization_version &&
    proof.authorization_version === boot.authorization_version &&
    proof.authorization_version === visible.origin.authorization_version &&
    proof.base_revision === String(visible.revision) &&
    proof.base_content_hash === visible.contentHash &&
    typeof proof.edit_token === "string" &&
    proof.edit_token.length > 0 &&
    proof.edit_token === visible.origin.edit_token &&
    Array.isArray(bundle.versions) &&
    Array.isArray(bundle.assets)
  );
}

export class SnapshotChanged extends Error {}
export async function sharedCursor(epoch: string) {
  const saved = await (await local).get("state", "sync_cursor");
  return saved?.epoch === epoch ? String(saved.cursor) : "";
}
export async function invalidateCursor(epoch: string, expected: string) {
  const tx = (await local).transaction("state", "readwrite");
  const saved = await tx.store.get("sync_cursor");
  if (saved?.epoch === epoch && saved.cursor === expected)
    await tx.store.delete("sync_cursor");
  await tx.done;
}

type Snapshot = {
  patch?: boolean;
  tree?: boolean;
  covered?: Note[];
  partial?: boolean;
  prune?: boolean;
  data: LibraryData;
  cursor?: string;
  library?: string;
  prior?: string;
  removed?: string[];
};

// A cursor certifies the entire window. Commit it together with bodies, index and headers.
export async function rememberBodies(
  data: CacheData,
  epoch: string,
  snapshot?: Snapshot,
) {
  const db = await local,
    tx = db.transaction(["state", "bodies"], "readwrite");
  const store = tx.objectStore("state"),
    bodies = tx.objectStore("bodies");
  try {
    const key = "body_index:" + epoch;
    const index: BodyIndex = (await store.get(key)) || {};
    const boot = await store.get("bootstrap");
    if (
      boot &&
      (boot.library_epoch !== epoch ||
        (snapshot?.library && boot.library_id !== snapshot.library))
    )
      throw new SnapshotChanged("缓存知识库已切换，请重新读取");
    const old = await store.get("sync_cursor");
    const cursor = old?.epoch === epoch ? old.cursor : "";
    if (snapshot?.prior !== undefined && cursor !== snapshot.prior)
      throw new SnapshotChanged("其他页面已推进同步，请重新读取");
    const cached = snapshot && (await store.get("cache"));
    const previous: LibraryData | undefined =
      cached?.epoch === epoch ? cached.data : undefined;
    const priorNotes = new Map(previous?.notes.map((n) => [n.id, n]));
    for (const n of snapshot?.covered || []) {
      const stored = priorNotes.get(n.id);
      if (
        !stored ||
        !cacheMatches(n, index[n.id]) ||
        !cacheMatches(stored, index[n.id]) ||
        !coversWindow(await bodies.get(epoch + ":" + n.id), n, boot)
      )
        throw new SnapshotChanged("已有修订未完整落盘，请重新同步");
    }
    const removed = new Set(snapshot?.removed);
    if (snapshot?.prune) {
      const visible = new Set(snapshot.data.notes.map((n) => n.id));
      for (const id of Object.keys(index))
        if (!visible.has(id)) removed.add(id);
    }
    for (const n of data.notes) {
      if (n.bodyLoaded === false) continue;
      if (
        [index[n.id], priorNotes.get(n.id)].some(
          (item) => item && BigInt(item.revision) > BigInt(n.revision),
        )
      )
        throw new SnapshotChanged("本机已有较新版本，请重新读取");
      await bodies.put(
        {
          note: { ...n, bodyLoaded: true, cached: true },
          versions: data.versions.filter((v) => v.noteId === n.id),
          assets: data.assets.filter((a) => a.noteId === n.id),
        },
        epoch + ":" + n.id,
      );
      index[n.id] = { revision: String(n.revision), hash: n.contentHash };
    }
    for (const id of removed) {
      delete index[id];
      await bodies.delete(epoch + ":" + id);
    }
    await store.put(index, key);
    if (snapshot) {
      // A page owns only the IDs in this patch. Merge under the same
      // transaction that validated the watermark and updated body records.
      const patch = snapshot.patch && (previous || snapshot.data);
      const incoming = patch ? data : snapshot.data;
      const touched = new Set([...removed, ...incoming.notes.map((n) => n.id)]);
      const keep = snapshot.partial || patch;
      const base = previous || patch || undefined;
      const notes = keep
        ? (base?.notes || []).filter((n) => !touched.has(n.id))
        : [];
      for (const n of incoming.notes) {
        const existing = priorNotes.get(n.id);
        if (existing && BigInt(existing.revision) > BigInt(n.revision))
          throw new SnapshotChanged("缓存目录已有较新版本");
        notes.push({
          ...n,
          body: "",
          bodyLoaded: false,
          cached: cacheMatches(n, index[n.id]),
        });
      }
      const slim = {
        ...(patch || snapshot.data),
        ...(snapshot.tree
          ? {
              folders: snapshot.data.folders,
              openedBranches: snapshot.data.openedBranches,
            }
          : {}),
        notes,
        versions: [],
        assets: keep
          ? [
              ...(base?.assets || []).filter((a) => !touched.has(a.noteId)),
              ...incoming.assets,
            ]
          : incoming.assets,
      };
      await store.put(
        { epoch, data: slim, lazy: true, cursor: snapshot.cursor || cursor },
        "cache",
      );
      if (snapshot.cursor)
        await store.put({ epoch, cursor: snapshot.cursor }, "sync_cursor");
    }
    await tx.done;
  } catch (e) {
    try {
      tx.abort();
    } catch {
      /* Already aborted by IndexedDB. */
    }
    await tx.done.catch(() => {});
    throw e;
  }
}
export async function cacheHeaders(
  data: LibraryData,
  epoch: string,
  cursor?: string,
) {
  await rememberBodies({ notes: [], versions: [], assets: [] }, epoch, {
    data,
    cursor,
  });
}
export async function migrateCache() {
  const cached = await (await local).get("state", "cache");
  if (cached && !cached.lazy) {
    await rememberBodies(cached.data, cached.epoch);
    await cacheHeaders(cached.data, cached.epoch);
  }
  return (await local).get("state", "cache");
}
export async function cachedBody(epoch: string, id: string) {
  return (await local).get("bodies", epoch + ":" + id) as Promise<
    BodyBundle | undefined
  >;
}

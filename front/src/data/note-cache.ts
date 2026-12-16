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
type Snapshot = {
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
      throw Error("缓存知识库已切换，请重新读取");
    if (snapshot?.cursor) {
      const old = await store.get("sync_cursor");
      if (
        snapshot.prior !== undefined &&
        (old?.epoch === epoch ? old.cursor : "") !== snapshot.prior
      )
        throw Error("其他页面已推进同步，请重新读取");
    }
    for (const n of data.notes) {
      if (n.bodyLoaded === false) continue;
      if (index[n.id] && BigInt(index[n.id].revision) > BigInt(n.revision))
        throw Error("本机已有较新版本，请重新读取");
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
    for (const id of snapshot?.removed || []) {
      delete index[id];
      await bodies.delete(epoch + ":" + id);
    }
    await store.put(index, key);
    if (snapshot) {
      const slim = {
        ...snapshot.data,
        notes: snapshot.data.notes.map((n) => ({
          ...n,
          body: "",
          bodyLoaded: false,
          cached: cacheMatches(n, index[n.id]),
        })),
        versions: [],
      };
      await store.put({ epoch, data: slim, lazy: true }, "cache");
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
    | {
        note: Note;
        versions: LibraryData["versions"];
        assets: LibraryData["assets"];
      }
    | undefined
  >;
}
export async function pruneCachedBodies(epoch: string, visible: Set<string>) {
  const db = await local,
    tx = db.transaction(["state", "bodies"], "readwrite");
  const index: BodyIndex =
    (await tx.objectStore("state").get("body_index:" + epoch)) || {};
  for (const id of Object.keys(index)) {
    if (!visible.has(id)) {
      await tx.objectStore("bodies").delete(epoch + ":" + id);
      delete index[id];
    }
  }
  await tx.objectStore("state").put(index, "body_index:" + epoch);
  await tx.done;
}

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
  (h.revision === String(n.revision) ||
    (!!n.contentHash && h.hash === n.contentHash));
export async function rememberBodies(
  data: Pick<LibraryData, "notes" | "versions" | "assets">,
  epoch: string,
) {
  const db = await local,
    tx = db.transaction(["state", "bodies"], "readwrite");
  const index: BodyIndex =
    (await tx.objectStore("state").get("body_index:" + epoch)) || {};
  for (const n of data.notes) {
    if (n.bodyLoaded === false) continue;
    await tx.objectStore("bodies").put(
      {
        note: { ...n, bodyLoaded: true, cached: true },
        versions: data.versions.filter((v) => v.noteId === n.id),
        assets: data.assets.filter((a) => a.noteId === n.id),
      },
      epoch + ":" + n.id,
    );
    index[n.id] = { revision: String(n.revision), hash: n.contentHash };
  }
  await tx.objectStore("state").put(index, "body_index:" + epoch);
  await tx.done;
}
export async function cacheHeaders(
  data: LibraryData,
  epoch: string,
  cursor?: string,
) {
  const slim = {
    ...data,
    notes: data.notes.map((n) => ({
      ...n,
      body: "",
      bodyLoaded: false,
      cached: n.cached || n.bodyLoaded !== false,
    })),
    versions: [],
  };
  const tx = (await local).transaction("state", "readwrite");
  await tx.store.put({ epoch, data: slim, lazy: true }, "cache");
  if (cursor) await tx.store.put({ epoch, cursor }, "sync_cursor");
  await tx.done;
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

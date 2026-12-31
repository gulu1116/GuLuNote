import { atomicWrite, startWrite } from "./idb";
import { sameAuthorization, sameScope, type Authorization, type LibraryScope } from "./operations";
import { noteLookup } from "../lib/domain";
import { idSet, groupBy, indexById } from "../lib/group-by";
import { openDB, type IDBPObjectStore } from "idb";
import { checksum } from "./sha256";
import { uid, type LibraryData, type Note } from "./types";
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
type ReadableStore = Pick<IDBPObjectStore, "getAll" | "getAllKeys" | "keyPath">;

// Keep one transaction open across all pages. Legacy drafts may have no key
// inside the value; the object store's actual primary key defines the next page.
// Return the first match, or keep visiting when the callback returns nothing.
export async function scanStore(store: ReadableStore, visit: (row: any) => boolean | void) {
  const limit = 32;
  let range: IDBKeyRange | undefined;
  for (;;) {
    const rows = await store.getAll(range, limit);
    for (const row of rows) if (visit(row)) return row;
    if (rows.length < limit) return;
    const last = store.keyPath === "operation_id"
      ? rows[limit - 1].operation_id
      : (await store.getAllKeys(range, limit))[limit - 1];
    range = IDBKeyRange.lowerBound(last, true);
  }
}

// Drafts and attachment holds share the device assigned in their own transaction.
export async function deviceId<Stores extends string[]>(
  store: IDBPObjectStore<unknown, Stores, "state", "readwrite">,
) {
  const saved = await store.get("device");
  if (saved) return saved as string;
  const id = uid();
  await store.put(id, "device");
  return id;
}

export type BodyIndex = Record<string, { revision: string; hash?: string }>;
export type OfflinePin = { section: string; folderId: string | null };

// Keep the legacy pin list visible while loading. Concurrent attempts for the same
// folder share one claim until one succeeds, all fail, or the user unpins it.
export async function updateOfflinePin(
  pin: OfflinePin,
  action: "pin" | "unpin" | { claim: string; success: boolean },
) {
  return atomicWrite(await local, ["state"], async (tx) => {
    const store = tx.objectStore("state");
    const key = "pin_claim:" + JSON.stringify([pin.section, pin.folderId]);
    const [saved, prior] = await Promise.all([store.get("offline_pins"), store.get(key)]);
    const pins: OfflinePin[] = saved || [];
    const same = (p: OfflinePin) => p.section === pin.section && p.folderId === pin.folderId;
    let claim: { id: string; pending: number } | undefined = prior;
    if (action === "pin") {
      if (!pins.some(same)) {
        claim = { id: uid(), pending: 0 };
        await store.put([...pins, pin], "offline_pins");
      }
      if (claim) {
        claim.pending++;
        await store.put(claim, key);
      }
      return claim?.id;
    }
    if (action !== "unpin") {
      if (claim?.id !== action.claim) return;
      if (action.success) {
        await store.delete(key);
        return;
      }
      if (--claim.pending > 0) {
        await store.put(claim, key);
        return;
      }
    }
    await store.delete(key);
    await store.put(pins.filter((p) => !same(p)), "offline_pins");
  });
}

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

// A partial read replaces every row owned by a touched note. Preserve order on
// both sides, even with duplicate IDs, and publish a fresh array on empty patches.
export function keptNotes(rows: Note[], touched: ReadonlySet<string>) {
  return touched.size ? rows.filter((row) => !touched.has(row.id)) : rows.slice();
}

export function patchDetails<T extends { noteId: string }>(
  rows: T[],
  touched: ReadonlySet<string>,
  added: T[],
) {
  if (!touched.size) return rows.concat(added);
  const next = rows.filter((row) => !touched.has(row.noteId));
  for (const row of added) next.push(row);
  return next;
}

export function groupBodies(data: Pick<CacheData, "versions" | "assets">) {
  const versions = groupBy(data.versions, (row) => row.noteId);
  const assets = groupBy(data.assets, (row) => row.noteId);
  return (note: Note): BodyBundle => ({
    note,
    versions: versions.get(note.id) || [],
    assets: assets.get(note.id) || [],
  });
}

// Empty lists are legitimate for a lazy read. Each loaded row is a
// note-specific reference, even when the underlying file bytes are shared.
function ownedBy(
  bundle: BodyBundle | undefined,
  id: string,
): bundle is BodyBundle {
  if (bundle?.note?.id !== id) return false;
  for (const rows of [bundle.versions, bundle.assets]) {
    if (!Array.isArray(rows)) return false;
    for (const row of rows)
      if (row?.noteId !== id || typeof row.id !== "string" || !row.id)
        return false;
  }
  return true;
}

type Scope = Authorization & {
  capabilities?: { note_recovery_v1?: boolean };
};

// A proof, when present, must describe exactly this header in this library.
// Only the legacy cache path below can accept a read without a proof.
function matchesRevision(body: Note, header: Note, scope: LibraryScope) {
  const proof = body.origin;
  return (
    typeof body.body === "string" &&
    body.title === header.title &&
    body.revision === header.revision &&
    body.contentHash === header.contentHash &&
    (!proof ||
      (sameScope(proof, scope) &&
        proof.base_revision === String(header.revision) &&
        proof.base_content_hash === header.contentHash))
  );
}

export function completeBody(body: Note, header: Note, scope: LibraryScope) {
  return (
    body.id === header.id &&
    body.bodyLoaded !== false &&
    !!body.origin &&
    matchesRevision(body, header, scope)
  );
}

function matchesHeader({ note }: BodyBundle, header: Note, boot: Scope) {
  const proof = note.origin;
  if (
    note.libraryEpoch !== boot.library_epoch ||
    note.bodyLoaded !== true ||
    typeof note.title !== "string" ||
    !matchesRevision(note, header, boot)
  )
    return false;
  // A legacy read without editing support must not acquire a new proof.
  if (!proof) return !header.origin && !boot.capabilities?.note_recovery_v1;
  return (
    !!boot.authorization_version &&
    proof.authorization_version === boot.authorization_version &&
    typeof proof.edit_token === "string" &&
    proof.edit_token.length > 0 &&
    (!header.origin ||
      (proof.edit_token === header.origin.edit_token &&
        proof.authorization_version === header.origin.authorization_version))
  );
}

// Unlike a lazy header, a covered window has a known body and original proof.
function coversWindow(
  bundle: BodyBundle | undefined,
  visible: Note,
  boot: Scope | undefined,
) {
  return (
    !!boot &&
    !!visible.origin &&
    ownedBy(bundle, visible.id) &&
    matchesHeader(bundle, visible, boot) &&
    bundle.note.body === visible.body
  );
}

export class SnapshotChanged extends Error {}
export class CursorAdvanced extends SnapshotChanged {}
export async function sharedCursor(epoch: string) {
  const saved = await (await local).get("state", "sync_cursor");
  return saved?.epoch === epoch ? String(saved.cursor) : "";
}
export async function invalidateCursor(epoch: string, expected: string) {
  const tx = startWrite(await local, "state");
  const saved = await tx.store.get("sync_cursor");
  if (saved?.epoch === epoch && saved.cursor === expected)
    await tx.store.delete("sync_cursor");
  await tx.done;
}

type Snapshot = {
  migrate?: boolean;
  mergeTasks?: (data: LibraryData) => LibraryData;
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
  return atomicWrite(await local, ["state", "bodies"], async (tx) => {
    const store = tx.objectStore("state"),
      bodies = tx.objectStore("bodies");
    const key = "body_index:" + epoch;
    // A task or tree patch still commits under the cursor lock. Its empty note
    // delta needs only the index key, not a clone of every cached revision.
    const noNotes = snapshot?.patch && !snapshot.prune && !snapshot.migrate &&
      !snapshot.covered?.length && !snapshot.removed?.length && !data.notes.length;
    const saved = noNotes ? await store.getKey(key) : await store.get(key);
    const index: BodyIndex = noNotes ? {} : saved || {};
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
      throw new CursorAdvanced("其他页面已推进同步，请重新读取");
    const cached = snapshot && (await store.get("cache"));
    if (snapshot?.migrate) {
      // The initial read is only a hint. A peer can replace or clear the legacy
      // snapshot before this transaction gets the write lock.
      if (!cached || cached.lazy) return;
      if (cached.epoch !== epoch) throw new SnapshotChanged("缓存知识库已切换，请重新读取");
      data = cached.data;
      snapshot = { data: cached.data };
    }
    const previous: LibraryData | undefined =
      cached?.epoch === epoch ? cached.data : undefined;
    const headers = previous?.notes ?? [];
    const covered = snapshot?.covered ?? [];
    const priorNotes = snapshot?.patch
      ? noteLookup(headers, idSet(data.notes, covered))
      : indexById(headers);
    for (const n of covered) {
      const stored = priorNotes.get(n.id);
      if (
        !stored ||
        stored.title !== n.title ||
        stored.libraryEpoch !== epoch ||
        !cacheMatches(n, index[n.id]) ||
        !cacheMatches(stored, index[n.id]) ||
        !coversWindow(await bodies.get(epoch + ":" + n.id), n, boot)
      )
        throw new SnapshotChanged("已有修订未完整落盘，请重新同步");
    }
    const removed = new Set(snapshot?.removed);
    if (snapshot?.prune) {
      const visible = idSet(snapshot.data.notes);
      for (const id of Object.keys(index))
        if (!visible.has(id)) removed.add(id);
    }
    const bundleFor = groupBodies(data);
    // Issue requests in order, bounding each burst within the same transaction.
    async function write<T>(rows: T[], apply: (row: T) => Promise<void>) {
      for (let i = 0; i < rows.length; i += 32)
        await Promise.all(rows.slice(i, i + 32).map(apply));
    }
    await write(data.notes, async (n) => {
      if (n.bodyLoaded === false) return;
      if (
        [index[n.id], priorNotes.get(n.id)].some(
          (item) => item && BigInt(item.revision) > BigInt(n.revision),
        )
      )
        throw new SnapshotChanged("本机已有较新版本，请重新读取");
      index[n.id] = { revision: String(n.revision), hash: n.contentHash };
      await bodies.put(
        bundleFor({ ...n, bodyLoaded: true, cached: true }),
        epoch + ":" + n.id,
      );
    });
    await write([...removed], async (id) => {
      delete index[id];
      await bodies.delete(epoch + ":" + id);
    });
    if (!saved || data.notes.length || removed.size) await store.put(index, key);
    if (snapshot) {
      // A page owns only the IDs in this patch. Merge under the same
      // transaction that validated the watermark and updated body records.
      const patch = snapshot.patch && (previous || snapshot.data);
      const incoming = patch ? data : snapshot.data;
      const keep = snapshot.partial || patch;
      const touched = removed;
      if (keep) for (const n of incoming.notes) touched.add(n.id);
      const base = previous || patch || undefined;
      const notes = keep
        ? keptNotes(base?.notes || [], touched)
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
        ...(snapshot.mergeTasks?.(patch || snapshot.data) ?? (patch || snapshot.data)),
        ...(snapshot.tree
          ? {
              folders: snapshot.data.folders,
              openedBranches: snapshot.data.openedBranches,
            }
          : {}),
        notes,
        versions: [],
        assets: keep
          ? patchDetails(base?.assets || [], touched, incoming.assets)
          : incoming.assets,
      };
      await store.put(
        { epoch, data: slim, lazy: true, cursor: snapshot.cursor || cursor },
        "cache",
      );
      if (snapshot.cursor)
        await store.put({ epoch, cursor: snapshot.cursor }, "sync_cursor");
    }
    // 仅在合并成功后返回事务实际读到的共享任务，不使用缺缓存时的页面兜底。
    if (snapshot?.patch && snapshot.mergeTasks && boot) return previous?.tasks;
  });
}
export async function migrateCache() {
  const cached = await (await local).get("state", "cache");
  if (!cached || cached.lazy) return cached;
  await rememberBodies(cached.data, cached.epoch, { data: cached.data, migrate: true });
  return (await local).get("state", "cache");
}
async function validContent(body: Note) {
  // The server's v1 content hash frames each UTF-8 field with its byte
  // length (backend/app/core/types.py). Opaque non-v1 hashes are compared above.
  if (body.contentHash && /^[0-9a-f]{64}$/.test(body.contentHash)) {
    const encoder = new TextEncoder();
    const title = encoder.encode(body.title);
    const markdown = encoder.encode(body.body);
    const bytes = new Uint8Array(1 + 8 + title.length + 8 + markdown.length);
    bytes[0] = 1;
    const sizes = new DataView(bytes.buffer);
    let offset = 1;
    for (const field of [title, markdown]) {
      sizes.setBigUint64(offset, BigInt(field.length));
      bytes.set(field, offset + 8);
      offset += 8 + field.length;
    }
    return (await checksum(bytes.buffer)) === body.contentHash;
  }
  return true;
}

export async function cachedBody(epoch: string, id: string) {
  const bundle = await (await local).get("bodies", epoch + ":" + id);
  if (ownedBy(bundle, id) && (await validContent(bundle.note))) return bundle;
}

// The online header supersedes the old directory entry. Check both a
// reusable package and a proposed repair against this same header and grant.
export async function pinBundle(
  header: Note,
  scope: Scope,
  repair?: BodyBundle,
) {
  if (!header.contentHash || header.libraryEpoch !== scope.library_epoch)
    return;
  if (!repair) {
    const saved = await cachedBody(scope.library_epoch, header.id);
    return saved && matchesHeader(saved, header, scope) ? saved : undefined;
  }
  if (
    ownedBy(repair, header.id) &&
    matchesHeader(repair, header, scope) &&
    (await validContent(repair.note))
  )
    return repair;
}

// A disconnected page has no in-memory body to compare. Check the current
// header, index and package in one snapshot before exposing any of its rows.
export async function offlineBody(header: Note, scope: Scope) {
  const { id } = header;
  const epoch = scope.library_epoch;
  const tx = (await local).transaction(["state", "bodies"]);
  const store = tx.objectStore("state");
  const [cache, index, boot, bundle] = await Promise.all([
    store.get("cache"),
    store.get("body_index:" + epoch),
    store.get("bootstrap"),
    tx.objectStore("bodies").get(epoch + ":" + id),
  ]);
  await tx.done;
  const stored: Note | undefined = cache?.data.notes.find(
    (n: Note) => n.id === id,
  );
  if (
    !stored ||
    cache.epoch !== epoch ||
    stored.libraryEpoch !== epoch ||
    !boot ||
    !sameAuthorization(boot, scope) ||
    !cacheMatches(stored, index?.[id]) ||
    !cacheMatches(header, index?.[id]) ||
    stored.title !== header.title ||
    header.libraryEpoch !== epoch ||
    !ownedBy(bundle, id) ||
    !matchesHeader(bundle, header, boot) ||
    (stored.origin &&
      stored.origin.edit_token !== bundle.note.origin?.edit_token) ||
    (header.bodyLoaded && header.body !== bundle.note.body)
  )
    return;
  return (await validContent(bundle.note)) ? bundle : undefined;
}

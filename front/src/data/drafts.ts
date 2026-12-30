import type { IDBPObjectStore } from "idb";
import type { Draft, Origin } from "./edit-session";
import { scanStore, local } from "./note-cache";
import { boot, restoreSession } from "./session";
import { uid } from "./types";

// Browsers clone sessionStorage when duplicating a tab. Each document needs its
// own writer identity; older drafts remain available through explicit recovery.
const writer = uid();

export async function draftPut(
  id: string,
  title: string,
  body: string,
  epoch?: string,
) {
  const db = await local;
  if (!boot) restoreSession(await db.get("state", "bootstrap"));
  if (!boot) throw Error("无法确定知识库身份");
  const key = [epoch || boot.library_epoch, writer, id].join(":");
  await db.put("drafts", { title, body, updatedAt: Date.now() }, key);
}

const belongs = (source: Origin | undefined, library: string) =>
  !source?.library_id || source.library_id === library;

export async function draftGet(id: string, epoch?: string) {
  const db = await local;
  if (!boot) restoreSession(await db.get("state", "bootstrap"));
  if (!boot) return undefined;
  const current = epoch || boot.library_epoch;
  const key = [current, writer, id].join(":");
  const own = await db.get("drafts", key);
  if (own) return { ...own, key };
  const drafts = await noteDrafts(db.transaction("drafts").store, id, current);
  const recovered = drafts
    .filter((d) => belongs(d.origin, boot.library_id))
    .sort(newestFirst)[0];
  return recovered ? { ...recovered, recovered: true } : undefined;
}

export async function assertSettled(id: string, origin: Origin) {
  const tx = (await local).transaction(["drafts", "outbox"]);
  const { library_id, library_epoch: epoch } = origin;
  const drafts = await noteDrafts(tx.objectStore("drafts"), id, epoch);
  if (
    drafts.some((d) => belongs(d.origin, library_id)) ||
    await scanStore(
      tx.objectStore("outbox"),
      (op) => op.note_id === id && op.library_epoch === epoch && belongs(op.body, library_id),
    )
  )
    throw Error("请先取出并处理本机草稿与待同步请求");
}

export async function exportLocalDrafts() {
  const tx = (await local).transaction(["drafts", "outbox"]);
  const [drafts, outbox] = await Promise.all([
    allDrafts(tx.objectStore("drafts")),
    tx.objectStore("outbox").getAll(),
  ]);
  return { drafts, outbox };
}

export async function listDrafts() {
  return allDrafts((await local).transaction("drafts").store);
}

// 旧草稿没有 seq、origin 和内部 key，始终认准对象仓库中的主键。
type StoredDraft = Pick<Draft, "key" | "updatedAt" | "title" | "body"> & Partial<Draft>;
type DraftStore<S extends string[]> = IDBPObjectStore<unknown, S, "drafts", "readonly">;
const newestFirst = (a: StoredDraft, b: StoredDraft) => b.updatedAt - a.updatedAt;

async function allDrafts<S extends string[]>(store: DraftStore<S>) {
  const [keys, rows] = await Promise.all([store.getAllKeys(), store.getAll()]);
  return rows
    .map((draft: StoredDraft, i) => {
      const key = String(keys[i]);
      const parts = key.split(":");
      return { ...draft, key, epoch: parts[0], noteId: parts.at(-1)! };
    })
    .sort(newestFirst);
}

async function noteDrafts<S extends string[]>(
  store: DraftStore<S>,
  id: string,
  epoch: string,
): Promise<StoredDraft[]> {
  // 分号是冒号的下一个码位，半开区间仅包含该世代的键。
  const range = IDBKeyRange.bound(epoch + ":", epoch + ";", false, true);
  const keys = (await store.getAllKeys(range)).filter((k) => String(k).endsWith(":" + id));
  return Promise.all(
    keys.map(async (key) => ({ ...(await store.get(key)), key: String(key) })),
  );
}

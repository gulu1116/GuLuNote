import {
  persist,
  requireReceipt,
  acknowledge,
  type EditSession,
  type Input,
} from "./edit-session";
import { local, scanStore } from "./note-cache";
import { checkScope } from "./operations";
import { submit } from "./requests";
import { connect } from "./session";
import { uid } from "./types";

let sending: Promise<number> | undefined;

export async function saveContent(session: EditSession, input: Input, manual: boolean) {
  const saved = persist(session, input, manual);
  const { seq, noteId } = session;
  const id = (await saved)!;
  const db = await local;
  if (sending) await sending;
  if ((await db.getKey("outbox", id)) !== undefined) {
    await flush();
    const remaining = await db.get("outbox", id);
    if (remaining)
      throw Error(remaining.blocked_reason || "请先处理前一笔未确认的保存");
  }
  await requireReceipt(session, id, seq);
  return noteId;
}

// 排序和刷新范围来自同一批操作。发送前在租约事务中重新取原文。
type SyncWindow = { epoch: string; affected: Set<string> };
type QueueEntry = { id: string; time: number; seq: number; blocked: boolean };

async function queuedOperations(sync?: SyncWindow) {
  const order: QueueEntry[] = [];
  await scanStore((await local).transaction("outbox").store, (op) => {
    if (sync && op.library_epoch === sync.epoch) sync.affected.add(op.note_id);
    order.push({
      id: op.operation_id,
      time: op.created_at,
      seq: Number(op.body?.client_seq),
      blocked: !!op.blocked_reason,
    });
  });
  return order.sort((a, b) => a.time - b.time || a.seq - b.seq);
}

export function flush(sync?: SyncWindow) {
  return sync ? queuedOperations(sync).then(sendQueued) : sendQueued();
}

function sendQueued(entries?: QueueEntry[]) {
  if (sending) return sending;
  sending = sendAll(entries).finally(() => {
    sending = undefined;
  });
  return sending;
}

async function sendAll(ordered?: QueueEntry[]) {
  const entries = ordered ?? (await queuedOperations());
  if (!entries.length) return 0;
  const db = await local;
  const token = uid();
  let sent = 0;
  try {
    for (const entry of entries) {
      const { id } = entry;
      // Refresh at both ends and before every possible write. A different tab
      // may have changed an isolated operation since we read the queue.
      if (
        entry.blocked && entry !== entries[0] && entry !== entries.at(-1) &&
        (await db.get("outbox", id))?.blocked_reason
      )
        continue;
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
          (await block.objectStore("outbox").getKey(id)) !== undefined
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

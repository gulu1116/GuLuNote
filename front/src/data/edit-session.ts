import { local } from "./note-cache";
import { uid, type Note } from "./types";

export type Origin = {
  library_id: string;
  library_epoch: string;
  authorization_version: string;
  edit_token: string;
  base_revision: string;
  base_content_hash: string;
};
export type Input = { title: string; body: string };
export type Draft = Input & {
  origin?: Origin;
  original: Input;
  updatedAt: number;
  session: string;
  seq: number;
  device: string;
  key: string;
  after?: string;
};
export type EditSession = {
  writer: string;
  noteId: string;
  epoch: string;
  key: string;
  seq: number;
  origin?: Origin;
  original: Input;
};

export function openEditor(note: Note): EditSession {
  const writer = uid();
  const epoch = note.libraryEpoch || "";
  return {
    writer,
    epoch,
    key: [epoch, writer, note.id].join(":"),
    noteId: note.id,
    origin: note.bodyLoaded === false ? undefined : note.origin,
    seq: 0,
    original: { title: note.title, body: note.body },
  };
}

export function proof(row: any): Origin | undefined {
  if (
    !row.library_id ||
    !row.library_epoch ||
    !row.edit_token ||
    !row.content_hash ||
    !row.authorization_version ||
    !row.revision
  )
    return;
  return {
    library_id: row.library_id,
    library_epoch: row.library_epoch,
    edit_token: row.edit_token,
    authorization_version: row.authorization_version,
    base_revision: String(row.revision),
    base_content_hash: row.content_hash,
  };
}

export function checkScope(boot: any, origin?: Origin) {
  if (
    !origin ||
    origin.library_id !== boot.library_id ||
    origin.library_epoch !== boot.library_epoch ||
    origin.authorization_version !== boot.authorization_version ||
    !boot.capabilities?.note_recovery_v1 ||
    boot.maintenance?.active
  )
    throw Error("原读取已隔离，请下载草稿或重新打开核对");
}

export async function persist(
  session: EditSession,
  input: Input,
  manual?: boolean,
) {
  const seq = ++session.seq;
  const { key, writer, noteId } = session;
  const db = await local;
  const tx = db.transaction(["drafts", "state", "outbox"], "readwrite");
  const state = tx.objectStore("state"),
    drafts = tx.objectStore("drafts");
  const head = await state.get(key);
  let device = await state.get("device");
  if (!device) {
    device = uid();
    await state.put(device, "device");
  }
  const origin: Origin | undefined = head?.origin || session.origin;
  const draft: Draft = {
    ...input,
    session: writer,
    key,
    seq,
    device,
    origin,
    original: head?.original || session.original,
    after: head?.tail,
    updatedAt: Date.now(),
  };
  const old = await drafts.get(key);
  if ((old?.seq || 0) < seq && (head?.accepted || 0) < seq)
    await drafts.put(draft, key);
  let operation: string | undefined;
  if (
    manual !== undefined &&
    origin &&
    origin.library_epoch === session.epoch &&
    (head?.seq || 0) < seq
  ) {
    operation = uid();
    const body = {
      ...origin,
      writer_id: writer,
      client_seq: String(seq),
      operation_id: operation,
      title: input.title,
      markdown: input.body,
      save_kind: manual ? "manual" : "auto",
    };
    await tx
      .objectStore("outbox")
      .put({
        operation_id: operation,
        note_id: noteId,
        library_epoch: session.epoch,
        key,
        body,
        after: head?.tail,
        created_at: Date.now(),
        sent: false,
      });
    await state.put({ ...head, seq, tail: operation, origin }, key);
  }
  await tx.done;
  if (manual !== undefined && !operation) throw Error("缺少原读取，草稿已隔离");
  return operation;
}

export async function acknowledge(op: any, result: any, lease: string) {
  const next = proof(result);
  const { key, body, note_id, operation_id } = op;
  if (
    !next ||
    next.library_id !== body.library_id ||
    next.library_epoch !== body.library_epoch ||
    next.authorization_version !== body.authorization_version ||
    result.id !== note_id ||
    result.operation_id !== operation_id ||
    result.writer_id !== body.writer_id ||
    result.accepted_client_seq !== body.client_seq ||
    BigInt(next.base_revision) !== BigInt(body.base_revision) + 1n
  )
    throw Error("保存回执不完整，请核对");
  const db = await local;
  const tx = db.transaction(["outbox", "drafts", "state"], "readwrite");
  const state = tx.objectStore("state"),
    queue = tx.objectStore("outbox"),
    drafts = tx.objectStore("drafts");
  const current = await queue.get(operation_id);
  if (
    (await state.get("sender"))?.token !== lease ||
    !current?.sent ||
    current.key !== key ||
    JSON.stringify(current.body) !== JSON.stringify(body)
  )
    throw Error("同步已由其他页面接管");
  const accepted = Number(body.client_seq),
    head = await state.get(key);
  const original = { title: body.title, body: body.markdown };
  const draft: Draft | undefined = await drafts.get(key);
  if (
    draft &&
    draft.session === body.writer_id &&
    draft.origin?.edit_token === body.edit_token
  ) {
    if (draft.seq === accepted) await drafts.delete(key);
    else if (draft.seq > accepted)
      await drafts.put(
        {
          ...draft,
          original,
          origin: next,
          after: draft.after === operation_id ? undefined : draft.after,
        },
        key,
      );
  }
  for (const child of await queue.getAll()) {
    if (
      child.after !== operation_id ||
      child.sent ||
      child.key !== key ||
      child.body?.writer_id !== body.writer_id ||
      Number(child.body.client_seq) <= accepted ||
      child.note_id !== note_id ||
      child.body.edit_token !== body.edit_token
    )
      continue;
    await queue.put({
      ...child,
      after: undefined,
      body: { ...child.body, ...next },
    });
  }
  await queue.delete(operation_id);
  await state.put(
    {
      ...head,
      accepted,
      original,
      origin: next,
      tail: head.tail === operation_id ? undefined : head.tail,
    },
    key,
  );
  await tx.done;
}

export async function discardDraft(key: string, seq: number) {
  const db = await local;
  const tx = db.transaction(["drafts", "outbox"], "readwrite");
  const pending = (await tx.objectStore("outbox").getAll()).filter(
    (op) => op.key === key,
  );
  if (
    pending.some((op) => op.sent && !op.blocked_reason) ||
    (await tx.objectStore("drafts").get(key))?.seq !== seq
  )
    throw Error("存在未决请求或新输入，请重新核对");
  for (const op of pending)
    await tx.objectStore("outbox").delete(op.operation_id);
  await tx.objectStore("drafts").delete(key);
  await tx.done;
}

export async function assertSettled(id: string) {
  const db = await local;
  const tx = db.transaction(["drafts", "outbox"]);
  if (
    (await tx.objectStore("drafts").getAllKeys()).some((k) =>
      String(k).endsWith(":" + id),
    ) ||
    (await tx.objectStore("outbox").getAll()).some((op) => op.note_id === id)
  )
    throw Error("请先取出并处理本机草稿与待同步请求");
}

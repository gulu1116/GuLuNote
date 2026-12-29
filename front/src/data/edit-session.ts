import { capabilities } from "./session";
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
  inputSeq?: number;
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
  lastOperation?: string;
  inputSeq?: number;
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
  if (manual === undefined) session.inputSeq = seq;
  const { key, writer, noteId, inputSeq } = session;
  const db = await local;
  const tx = db.transaction(["drafts", "state", "outbox"], "readwrite");
  const state = tx.objectStore("state"),
    drafts = tx.objectStore("drafts");
  const head = await state.get(key);
  if (inputSeq && head?.cancelled >= inputSeq)
    throw Error("这次输入已在另一页面放弃，请先核对或重新编辑");
  let device = await state.get("device");
  if (!device) {
    device = uid();
    await state.put(device, "device");
  }
  if (head?.tail) {
    const parent = await tx.objectStore("outbox").get(head.tail);
    if (
      !parent ||
      parent.key !== key ||
      parent.note_id !== noteId ||
      parent.body?.writer_id !== writer ||
      parent.library_epoch !== session.epoch ||
      Number(parent.body.client_seq) >= seq
    )
      throw Error("前序保存已断开，请先取出并处理本机草稿");
  }
  const origin: Origin | undefined = head?.origin || session.origin;
  const draft: Draft = {
    ...input,
    session: writer,
    key,
    seq,
    inputSeq,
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
      ...(capabilities()?.activity_history_enabled ||
      capabilities()?.word_history_enabled
        ? { edited_at: new Date(draft.updatedAt).toISOString() }
        : {}),
    };
    await tx.objectStore("outbox").put({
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
  if (seq === session.seq) session.lastOperation = operation;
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
  // Advance the entire provable suffix, retaining each child's immediate dependency.
  const suffix = (await queue.getAll()).filter(
    (child) => child.key === key && child.operation_id !== operation_id,
  );
  const sameBase = (value?: Origin) =>
    !!value &&
    (
      [
        "library_id",
        "library_epoch",
        "authorization_version",
        "base_revision",
        "base_content_hash",
        "edit_token",
      ] as const
    ).every((field) => value[field] === body[field]);
  let parent = operation_id,
    last = accepted;
  for (;;) {
    const children = suffix.filter((child) => child.after === parent);
    if (children.length !== 1) break;
    const [child] = children;
    const seq = Number(child.body?.client_seq);
    if (
      child.sent ||
      child.blocked_reason ||
      !Number.isSafeInteger(seq) ||
      seq <= last ||
      child.body?.operation_id !== child.operation_id ||
      child.body?.writer_id !== body.writer_id ||
      child.library_epoch !== body.library_epoch ||
      child.note_id !== note_id ||
      !sameBase(child.body)
    )
      break;
    await queue.put({
      ...child,
      after: parent === operation_id ? undefined : parent,
      body: { ...child.body, ...next },
    });
    parent = child.operation_id;
    last = seq;
  }
  if (
    draft &&
    draft.key === key &&
    draft.session === body.writer_id &&
    sameBase(draft.origin)
  ) {
    if (draft.seq === accepted) await drafts.delete(key);
    else if (
      draft.seq >= last &&
      head.tail === parent &&
      (draft.after === parent || (draft.seq === last && last > accepted))
    ) {
      await drafts.put(
        {
          ...draft,
          original,
          origin: next,
          after: parent === operation_id ? undefined : parent,
        },
        key,
      );
    }
  }
  await queue.delete(operation_id);
  await state.put(
    {
      ...head,
      accepted,
      receipt: {
        library_id: next.library_id,
        library_epoch: next.library_epoch,
        note_id,
        operation_id,
        writer_id: result.writer_id,
        accepted_client_seq: result.accepted_client_seq,
      },
      original,
      origin: next,
      tail: head.tail === operation_id ? undefined : head.tail,
    },
    key,
  );
  await tx.done;
}

export async function discardDraft(
  key: string,
  seq?: number,
  expected?: Input & { updatedAt?: number },
) {
  const db = await local;
  const tx = db.transaction(["drafts", "outbox", "state"], "readwrite");
  const queue = tx.objectStore("outbox"),
    state = tx.objectStore("state"),
    drafts = tx.objectStore("drafts");
  const draft = await drafts.get(key),
    head = await state.get(key);
  const pending = (await queue.getAll()).filter((op) => op.key === key);
  if (
    !draft ||
    draft.seq !== seq ||
    (draft.key && draft.key !== key) ||
    (seq === undefined &&
      (!expected ||
        expected.title !== draft.title ||
        expected.body !== draft.body ||
        expected.updatedAt !== draft.updatedAt)) ||
    pending.some(
      (op) =>
        (op.sent && !op.rejected) ||
        !seq ||
        op.body?.writer_id !== draft.session ||
        [op.library_epoch, op.body?.writer_id, op.note_id].join(":") !== key ||
        !(Number(op.body?.client_seq) <= seq),
    ) ||
    (head?.tail &&
      (head.seq > Number(seq) ||
        !pending.some((op) => op.operation_id === head.tail)))
  )
    throw Error("存在未决请求或新输入，请重新核对");
  for (const op of pending) await queue.delete(op.operation_id);
  if (seq !== undefined)
    await state.put({ ...head, tail: undefined, cancelled: seq }, key);
  await drafts.delete(key);
  await tx.done;
}
export async function assertSettled(id: string, origin: Origin) {
  const db = await local;
  const tx = db.transaction(["drafts", "outbox"]);
  const drafts = tx.objectStore("drafts");
  const keys = await drafts.getAllKeys(),
    rows = await drafts.getAll();
  const same = (o?: Origin) =>
    !o?.library_id || o.library_id === origin.library_id;
  if (
    keys.some(
      (key, i) =>
        String(key).startsWith(origin.library_epoch + ":") &&
        String(key).endsWith(":" + id) &&
        same(rows[i].origin),
    ) ||
    (await tx.objectStore("outbox").getAll()).some(
      (op) =>
        op.note_id === id &&
        op.library_epoch === origin.library_epoch &&
        same(op.body),
    )
  )
    throw Error("请先取出并处理本机草稿与待同步请求");
}

// One bounded receipt per writer. A superseded or missing receipt cannot prove this save.
export async function requireReceipt(
  session: EditSession,
  operation: string,
  seq: number,
) {
  const head = await (await local).get("state", session.key);
  checkReceipt(head, session, operation, seq);
}

function checkReceipt(
  head: any,
  session: EditSession,
  operation: string,
  seq: number,
) {
  const receipt = head?.receipt;
  if (head?.cancelled >= seq)
    throw Error("这次输入已在另一页面放弃，请先核对或重新编辑");
  if (
    !receipt ||
    !session.origin ||
    receipt.library_id !== session.origin.library_id ||
    receipt.library_epoch !== session.epoch ||
    receipt.note_id !== session.noteId ||
    receipt.writer_id !== session.writer ||
    receipt.operation_id !== operation ||
    receipt.accepted_client_seq !== String(seq) ||
    head.accepted !== seq
  )
    throw Error("未找到本次保存的匹配回执，请核对草稿");
}

// A background retry can finish after the original save already reported a network error.
export async function editorSyncState(
  session: EditSession,
  input: Input,
  note: Note,
) {
  const { seq, lastOperation } = session;
  const tx = (await local).transaction(["state", "drafts"]);
  const [head, draft] = await Promise.all([
    tx.objectStore("state").get(session.key),
    tx.objectStore("drafts").get(session.key),
  ]);
  if (!note.origin || head?.origin?.edit_token !== note.origin.edit_token)
    return "conflict";
  if (
    !lastOperation ||
    seq !== session.seq ||
    draft ||
    head.tail ||
    note.id !== session.noteId ||
    note.libraryEpoch !== session.epoch ||
    note.title !== input.title ||
    note.body !== input.body ||
    head.original?.title !== input.title ||
    head.original?.body !== input.body
  )
    return "pending";
  checkReceipt(head, session, lastOperation, seq);
  return "confirmed";
}

// An earlier successful disk write may have been explicitly discarded in a different tab.
export async function localInput(session: EditSession, input: Input) {
  const { key, writer, inputSeq, epoch, origin } = session;
  const draft: Draft | undefined = await (await local).get("drafts", key);
  return (
    !!draft &&
    !!inputSeq &&
    draft.key === key &&
    draft.inputSeq === inputSeq &&
    draft.session === writer &&
    draft.origin?.library_id === origin?.library_id &&
    (!draft.origin || draft.origin.library_epoch === epoch) &&
    draft.title === input.title &&
    draft.body === input.body
  );
}

export async function cancelledInput(session: EditSession) {
  const head = await (await local).get("state", session.key);
  return !!session.inputSeq && head?.cancelled >= session.inputSeq;
}

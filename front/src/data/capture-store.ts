import { openDB } from "idb";
import { atomicWrite } from "./idb";
import { receiptPath, type Authorization } from "./operations";
import { activeAuthorization, api, connect, write } from "./session";
import { today, uid } from "./types";
import { checksum, describeFile, uploadStatusPath } from "./upload-anchor";

export const updated = () =>
  window.dispatchEvent(new Event("gulunote:captures"));

type PendingFile = {
  cancel: string;
  create: string;
  complete: string;
  file: File;
};
export type Input = {
  markdown: string;
  files: File[];
  source?: string;
  draftVersion?: string;
};
export type Pending = {
  origin: Authorization;
  capture_id: string;
  operation_id: string;
  timezone: string;
  captured_at: string;
  day_key: string;
  markdown: string;
  source?: string;
  files: PendingFile[];
  timeline_only: boolean;
};
export function freeze(
  input: Input,
  zone: string,
  timelineOnly: boolean,
): Pending {
  const at = new Date();
  return {
    origin: activeAuthorization(),
    capture_id: uid(),
    operation_id: uid(),
    timezone: zone,
    day_key: today(zone, at),
    captured_at: at.toISOString(),
    source: input.source,
    markdown: input.markdown,
    timeline_only: timelineOnly,
    files: input.files.map((file) => ({
      file,
      create: uid(),
      complete: uid(),
      cancel: uid(),
    })),
  };
}

const queue = () =>
  openDB("gulunote-capture-v1", 1, {
    upgrade(db) {
      db.createObjectStore("pending", { keyPath: "capture_id" });
      db.createObjectStore("draft");
    },
  });
let connection: ReturnType<typeof queue> | undefined;
const store = () => (connection ??= queue());
export async function saveDraft(key: string, input: Input, previous: Input) {
  if (!input.markdown && !input.files.length) return finishDraft(key, previous);
  await (await store()).put("draft", input, key);
}
export async function draft(key: string): Promise<Input | undefined> {
  const tx = (await store()).transaction("draft", "readwrite");
  const input: Input | undefined = await tx.store.get(key);
  if (input?.files.length && !input.draftVersion) {
    // 给带附件的旧草稿补上标识，不能仅用文件名和大小判断原件。
    input.draftVersion = uid();
    try {
      await Promise.all([tx.store.put(input, key), tx.done]);
    } catch {
      // 空间不足时仍可取回原件。未写入的标识不会匹配并删除旧草稿。
    }
  }
  return input;
}

// 清空和入队只移除本次输入。旧窗口可能没有版本或沿用原版本，所以还要核对内容。
export async function finishDraft(key: string, input: Input, row?: Pending) {
  await atomicWrite(await store(), row ? ["pending", "draft"] : ["draft"], async (tx) => {
    const drafts = tx.objectStore("draft");
    const current: Input | undefined = await drafts.get(key);
    if (row) await tx.objectStore("pending").add(row);
    if (
      current &&
      current.draftVersion === input.draftVersion &&
      current.markdown === input.markdown &&
      current.source === input.source &&
      current.files.length === input.files.length &&
      current.files.every((file, i) => {
        const other = input.files[i];
        return (
          file.name === other.name &&
          file.size === other.size &&
          file.type === other.type &&
          file.lastModified === other.lastModified
        );
      })
    ) await drafts.delete(key);
  });
  if (row) updated();
}
// 设置和待发列表都保留本库旧世代的输入。读完同一快照后再核对资料库。
async function pendingInLibrary() {
  const rows: Pending[] = await (await store()).getAll("pending");
  if (!rows.length) return rows;
  const { library_id } = activeAuthorization();
  return rows.filter((row) => row.origin.library_id === library_id);
}

export async function pending() {
  return (await pendingInLibrary()).sort((a, b) =>
    a.captured_at.localeCompare(b.captured_at),
  );
}

export async function pendingCount() {
  return (await pendingInLibrary()).length;
}

async function upload(row: Pending, item: PendingFile) {
  const { file, create, complete } = item;
  const owner = { ...row.origin, capture_id: row.capture_id };
  const { upload_id } = await write("/uploads", {
    ...owner,
    operation_id: create,
    ...describeFile(file),
  });
  const url = "/uploads/" + upload_id;
  let state = await api(uploadStatusPath(url, owner, { capture_id: row.capture_id }));
  if (["created", "failed"].includes(state.state)) {
    state = await api(url + "/body", {
      method: "PUT",
      body: file,
      headers: {
        "Content-Type": "application/octet-stream",
        "X-Library-Epoch": owner.library_epoch,
      },
    });
  }
  if (
    Number(state.received_bytes) !== file.size ||
    state.sha256 !== (await checksum(file))
  )
    throw Error("请核对附件大小和摘要，再重试上传");
  if (state.asset_id) return state.asset_id;
  return (
    await write(url + "/complete", { ...row.origin, operation_id: complete })
  ).asset_id;
}

function checkPending(row: Pending, latest?: Pending) {
  if (latest?.operation_id !== row.operation_id)
    throw Error("待发记录已变化，请重新核对");
}

async function current(row: Pending) {
  checkPending(row, await (await store()).get("pending", row.capture_id));
}

// 不支持 Web Locks 时，网络往返期间另一窗口可能已移除附件或收到提交回执。
async function commitPending(row: Pending, files?: PendingFile[]) {
  await atomicWrite(await store(), ["pending"], async (tx) => {
    const queue = tx.objectStore("pending");
    const latest = await queue.get(row.capture_id);
    if (!latest && !files) return; // 同一次发送已由另一窗口确认。
    checkPending(row, latest);
    if (files && (files.length || row.markdown.trim()))
      await queue.put({ ...row, operation_id: uid(), files });
    else await queue.delete(row.capture_id);
  });
  updated();
}

async function deliver(row: Pending) {
  await current(row);
  const { origin, files, ...payload } = row;
  const boot = await connect();
  if (
    boot.library_id !== origin.library_id ||
    boot.library_epoch !== origin.library_epoch
  )
    throw Error("笔记库已变化，请先取回本机输入");
  const receipt = await api(receiptPath(row.operation_id, origin.library_epoch));
  let result = receipt.result;
  if (receipt.state !== "committed") {
    if (
      boot.authorization_version !== origin.authorization_version ||
      !boot.capabilities.capture_enabled
    )
      throw Error("原授权已失效，请取回内容并重新确认");
    const asset_ids: string[] = [];
    for (const file of files) asset_ids.push(await upload(row, file));
    result = await write("/captures", { ...origin, ...payload, asset_ids });
  }
  if (result?.id !== row.capture_id)
    throw Error("回执不匹配，输入仍保存在本机");
  await commitPending(row);
  return result;
}
const sending = new Map<string, Promise<any>>();
export function send(row: Pending) {
  const id = row.capture_id;
  const started = sending.get(id);
  if (started) return started;
  const attempt = (
    navigator.locks
      ? navigator.locks.request("capture:" + id, () => deliver(row))
      : deliver(row)
  ).finally(() => sending.delete(id));
  sending.set(id, attempt);
  return attempt;
}

// A just-submitted capture may still be creating its journal on the server.
export async function settleDay(day: string) {
  if (!sending.size) return;
  // 先确定队列非空，再在同一快照中仅读取正在发送的记录。其他页面可能已确认。
  const queue = (await store()).transaction("pending").store;
  if (!(await queue.getAllKeys(undefined, 1)).length) return;
  const rows: (Pending | undefined)[] = await Promise.all(
    Array.from(sending.keys(), (id) => queue.get(id)),
  );
  const { library_id } = activeAuthorization();
  const waits: Promise<unknown>[] = [];
  for (const row of rows)
    if (
      row &&
      row.origin.library_id === library_id &&
      row.day_key === day &&
      !row.timeline_only
    ) {
      const attempt = sending.get(row.capture_id);
      if (attempt) waits.push(attempt);
    }
  await Promise.allSettled(waits);
}

export async function removePendingFile(row: Pending, item: PendingFile) {
  const { origin, capture_id } = row;
  const action = async () => {
    await current(row);
    const boot = await connect();
    if (
      boot.library_id !== origin.library_id ||
      boot.library_epoch !== origin.library_epoch ||
      boot.authorization_version !== origin.authorization_version ||
      !boot.capabilities.capture_enabled
    )
      throw Error("授权或笔记库已变化，请取回原文件");
    const lookup = (id: string) =>
      api(receiptPath(id, origin.library_epoch));
    if ((await lookup(row.operation_id)).state === "committed")
      throw Error("记录已提交，请重试同步以取回原回执");
    const create = await lookup(item.create);
    if (create.state === "committed") {
      const url = "/uploads/" + create.result.upload_id;
      const status = await api(uploadStatusPath(url, origin, { capture_id }));
      if (status.state === "receiving") throw Error("附件仍在接收，请稍后重试");
      if (status.asset_id && status.sha256 !== (await checksum(item.file)))
        throw Error("附件摘要不一致，请核对原件");
      const payload = {
        ...origin,
        operation_id: item.cancel,
        capture_id,
        upload_operation_id: item.create,
        asset_id: status.asset_id,
        sha256: status.sha256,
      };
      if (status.state !== "cancelled") {
        const result = await write(
          url + "/cancel",
          status.asset_id ? payload : { ...origin, operation_id: item.cancel },
        );
        if (
          status.asset_id
            ? !result.released || result.asset_id !== status.asset_id
            : result.state !== "cancelled"
        )
          throw Error("暂存附件未解除，保留待发送文件");
      }
    }
    await commitPending(row, row.files.filter((x) => x.create !== item.create));
  };
  if (sending.has(capture_id)) throw Error("上传处理中，请稍后重试");
  return navigator.locks
    ? navigator.locks.request("capture:" + capture_id, action)
    : action();
}

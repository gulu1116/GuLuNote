import { authorization, receiptPath, type Authorization, type EditGrant } from "../data/operations";
import { openDB, type IDBPTransaction } from "idb";
import {
  api,
  capabilities,
  connect,
  getAuthorizationVersion,
  libraryScope,
  write,
} from "../data/session";
import { checksum, describeFile, uploadStatusPath } from "../data/upload-anchor";
import { today, uid } from "../data/types";

export const CAPTURE_LIMIT = 20_000;

export type Proof = EditGrant & {
  id: string;
  revision: string;
  content_hash?: string;
};
export type Target = {
  conversion_id: string;
  target_id: string;
  target_type: "note" | "task" | "project";
  line_id: string | null;
  created_at: string;
};
export type Source = Proof & {
  markdown: string;
  targets: Target[];
  assets: { id: string; name: string; mime: string }[];
};
export type Check = {
  position: number;
  checked: boolean;
  excerpt: string;
  line_id?: string | null;
};
export type Capture = Source & {
  checkboxes?: Check[];
  day_key: string;
  captured_at: string;
  timezone: string;
  synced_at: string;
  projection_state: string;
  processed: boolean;
  source?: string;
  note_id?: string;
  trashed_at?: string;
};
export type Timeline = {
  items: Capture[];
  next_before?: string;
  today: string;
};
export const flags = () => capabilities() || {};
export function scope(): Authorization {
  const [library_id, library_epoch] = libraryScope().split(".");
  const authorization_version = getAuthorizationVersion();
  if (!library_epoch || !authorization_version) throw Error("请先连接笔记库");
  return { library_id, library_epoch, authorization_version };
}
export function expected(row: Proof) {
  return {
    ...authorization(row),
    expected_revision: row.revision,
    edit_token: row.edit_token,
  };
}
export function timeLabel(row: Capture) {
  return new Date(row.captured_at).toLocaleTimeString("zh-CN", {
    timeZone: row.timezone,
    hour12: false,
    hour: "2-digit",
    minute: "2-digit",
  });
}
export const targetUrl = (t: Target) =>
  t.target_type === "note"
    ? "/notes/" + t.target_id
    : t.target_type === "project"
      ? "/projects/" + t.target_id
      : "/planner?task=" + t.target_id;
export const updated = () =>
  window.dispatchEvent(new Event("gulunote:captures"));
export const message = (error: unknown) =>
  error instanceof Error ? error.message : "请重新连接并核对原记录";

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
    origin: scope(),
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

async function changeQueue(
  stores: string[],
  apply: (tx: IDBPTransaction<unknown, string[], "readwrite">) => Promise<void>,
) {
  const tx = (await store()).transaction(stores, "readwrite");
  try {
    await apply(tx);
    await tx.done;
  } catch (error) {
    try {
      tx.abort();
    } catch {
      // 请求失败时 IndexedDB 可能已中止此事务。
    }
    await tx.done.catch(() => {});
    throw error;
  }
}

// 清空和入队只移除本次输入。旧窗口可能没有版本或沿用原版本，所以还要核对内容。
export async function finishDraft(key: string, input: Input, row?: Pending) {
  await changeQueue(row ? ["pending", "draft"] : ["draft"], async (tx) => {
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
export async function pending(): Promise<Pending[]> {
  const rows: Pending[] = await (await store()).getAll("pending");
  return rows
    .filter((p) => p.origin.library_id === scope().library_id)
    .sort((a, b) => a.captured_at.localeCompare(b.captured_at));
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
  await changeQueue(["pending"], async (tx) => {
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
  const rows = await pending();
  await Promise.allSettled(
    rows
      .filter((row) => row.day_key === day && !row.timeline_only)
      .map((row) => sending.get(row.capture_id)),
  );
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

export function toggleLine(body: string, item: Check) {
  const lines = body.split(/(\r\n|\n|\r)/);
  const i = item.position * 2;
  const match = lines[i]?.match(
    /^((?:[ \t]*>[ \t]*)*[ \t]*(?:(?:[-*+]|\d+[.)])[ \t]+)?)\[([ xX])\](?:[ \t]+|$)(.*)$/,
  );
  if (
    !match ||
    match[3] !== item.excerpt ||
    (match[2] !== " ") !== item.checked
  )
    throw Error("原行已变化，请打开正文核对");
  const pos = match[1].length + 1;
  lines[i] =
    lines[i].slice(0, pos) +
    (item.checked ? " " : "x") +
    lines[i].slice(pos + 1);
  return lines.join("");
}

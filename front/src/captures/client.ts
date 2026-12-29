import { openDB } from "idb";
import {
  api,
  capabilities,
  connect,
  getAuthorizationVersion,
  libraryScope,
  write,
} from "../data/session";
import { checksum } from "../data/upload-anchor";
import { today, uid } from "../data/types";

export type Scope = {
  library_id: string;
  library_epoch: string;
  authorization_version: string;
};
export type Proof = Scope & {
  id: string;
  revision: string;
  edit_token: string;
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
  block_id?: string;
  trashed_at?: string;
};
export type Timeline = {
  items: Capture[];
  next_before?: string;
  today: string;
  timezone: string;
};
export const flags = () => capabilities() || {};
export function scope(): Scope {
  const [library_id, library_epoch] = libraryScope().split(".");
  const authorization_version = getAuthorizationVersion();
  if (!library_epoch || !authorization_version) throw Error("请先连接笔记库");
  return { library_id, library_epoch, authorization_version };
}
export function expected(row: Proof) {
  const {
    library_id,
    library_epoch,
    authorization_version,
    revision,
    edit_token,
  } = row;
  return {
    library_id,
    library_epoch,
    authorization_version,
    expected_revision: revision,
    edit_token,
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
export type Input = { markdown: string; files: File[]; source?: string };
export type Pending = {
  origin: Scope;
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
  at = new Date(),
): Pending {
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
export async function saveDraft(key: string, input: Input) {
  const db = await store();
  if (input.markdown || input.files.length) await db.put("draft", input, key);
  else await db.delete("draft", key);
}
export async function draft(key: string): Promise<Input | undefined> {
  return (await store()).get("draft", key);
}
export async function enqueue(row: Pending, key: string) {
  const db = await store();
  const tx = db.transaction(["pending", "draft"], "readwrite");
  await tx.objectStore("pending").add(row);
  await tx.objectStore("draft").delete(key);
  await tx.done;
  updated();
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
    file_name: file.name,
    category: file.type.startsWith("image/") ? "image" : "attachment",
    declared_mime: file.type || "application/octet-stream",
    expected_bytes: file.size,
  });
  const url = "/uploads/" + upload_id;
  const query = new URLSearchParams({
    library_id: owner.library_id,
    library_epoch: owner.library_epoch,
    capture_id: row.capture_id,
  });
  let state = await api(url + "?" + query);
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

async function current(row: Pending) {
  const latest: Pending | undefined = await (
    await store()
  ).get("pending", row.capture_id);
  if (latest?.operation_id !== row.operation_id)
    throw Error("待发记录已变化，请重新核对");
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
  const receipt = await api(
    "/operations/" +
      row.operation_id +
      "?library_epoch=" +
      origin.library_epoch,
  );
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
  await (await store()).delete("pending", row.capture_id);
  updated();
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
      api("/operations/" + id + "?library_epoch=" + origin.library_epoch);
    if ((await lookup(row.operation_id)).state === "committed")
      throw Error("记录已提交，请重试同步以取回原回执");
    const create = await lookup(item.create);
    if (create.state === "committed") {
      const url = "/uploads/" + create.result.upload_id;
      const params = new URLSearchParams({
        library_id: origin.library_id,
        library_epoch: origin.library_epoch,
        capture_id,
      });
      const status = await api(url + "?" + params);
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
    const db = await store();
    const remaining = row.files.filter((x) => x.create !== item.create);
    if (remaining.length || row.markdown.trim())
      await db.put("pending", {
        ...row,
        operation_id: uid(),
        files: remaining,
      });
    else await db.delete("pending", capture_id);
    updated();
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

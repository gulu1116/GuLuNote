import { api, boot, connect, write } from "./session";
import { readBackNote } from "./server";
import { submit } from "./requests";
import { checkScope, editGrant } from "./operations";
import { local, deviceId } from "./note-cache";
import { assertSettled } from "./drafts";
import { originalNote, type EditSession, type Origin } from "./edit-session";
import { anchor, checksum, describeFile, uploadStatusPath, type UploadAnchor } from "./upload-anchor";
import { uid, type Note } from "./types";

export type UploadOptions = {
  slot?: UploadAnchor;
  signal?: AbortSignal;
  onProgress?: (sent: number, total: number) => void;
};
function uploadBody(
  id: string,
  file: File,
  epoch: string,
  options: UploadOptions,
) {
  return new Promise<void>((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    const abort = () => xhr.abort();
    const finish = (error?: Error) => {
      options.signal?.removeEventListener("abort", abort);
      error ? reject(error) : resolve();
    };
    if (options.signal?.aborted)
      return reject(new DOMException("上传已取消", "AbortError"));
    xhr.open("PUT", `/api/v1/uploads/${id}/body`);
    xhr.timeout = 300000;
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
    xhr.setRequestHeader("X-Library-Epoch", epoch);
    xhr.setRequestHeader("X-CSRF-Token", boot.csrf_token);
    xhr.upload.onprogress = (event) =>
      options.onProgress?.(event.loaded, file.size);
    xhr.onerror = () => finish(Error("上传中断，请检查连接后重试"));
    xhr.ontimeout = () => finish(Error("上传超时，请重试"));
    xhr.onabort = () => finish(new DOMException("上传已取消", "AbortError"));
    xhr.onload = () => {
      try {
        const body = JSON.parse(xhr.responseText);
        if (xhr.status < 200 || xhr.status >= 300 || !body.data)
          throw Error(body.error?.message || "上传失败");
        finish();
      } catch (error) {
        finish(error instanceof Error ? error : Error("上传响应无效"));
      }
    };
    options.signal?.addEventListener("abort", abort, { once: true });
    xhr.send(file);
  });
}
export async function uploadServer(
  noteId: string,
  file: File,
  epoch?: string,
  options: UploadOptions = {},
) {
  if (!boot) await connect();
  if (options.signal?.aborted)
    throw new DOMException("上传已取消", "AbortError");
  const libraryEpoch = epoch || boot.library_epoch;
  const slot =
    options.slot || anchor(file, libraryEpoch, noteId, uid(), 0, boot);
  if (
    slot.epoch !== libraryEpoch ||
    slot.noteId !== noteId ||
    slot.size !== file.size ||
    slot.name !== file.name
  )
    throw Error("文件与原上传位置不匹配");
  const { library_id, authorization_version } = slot;
  if (!library_id || !authorization_version)
    throw Error("旧上传缺少原库凭据，请重新选择文件");
  const scope = {
    library_id,
    library_epoch: libraryEpoch,
    authorization_version,
  };
  checkScope(await connect(), scope);
  const hash = await checksum(file);
  if (slot.hash && slot.hash !== hash) throw Error("原文件摘要不匹配");
  slot.hash = hash;
  if (!slot.uploadId) {
    const u = await submit("/uploads", "POST", {
      ...scope,
      operation_id: slot.id,
      ...(slot.edit_token
        ? { writer_id: slot.session, edit_token: slot.edit_token }
        : {}),
      note_id: noteId,
      ...describeFile(file),
    });
    slot.uploadId = u.upload_id;
    if (options.slot) {
      const tx = (await local).transaction("state", "readwrite");
      const key = "upload:" + slot.id,
        original = await tx.store.get(key);
      if (!original || original.resolution || original.session !== slot.session)
        throw Error("原上传已取消或已在处理");
      await tx.store.put(slot, key);
      await tx.done;
    }
  }
  const path = "/uploads/" + slot.uploadId;
  const status = () => api(uploadStatusPath(path, scope, { note_id: noteId }));
  let current = await status();
  if (["created", "failed"].includes(current.state)) {
    try {
      await uploadBody(slot.uploadId!, file, libraryEpoch, options);
    } catch (e) {
      current = await status();
      if (!["received", "finalized"].includes(current.state)) throw e;
    }
    current = await status();
  }
  if (options.signal?.aborted)
    throw new DOMException("上传已取消", "AbortError");
  if (
    !["received", "finalized"].includes(current.state) ||
    current.received_bytes !== file.size ||
    current.sha256 !== hash ||
    current.note_id !== noteId
  )
    throw Error("文件仍在接收或摘要不匹配，请稍后核对");
  const result =
    current.state === "finalized"
      ? current
      : await submit(path + "/complete", "POST", {
          ...scope,
          operation_id: slot.completion,
        });
  if (!result.asset_id) throw Error("原件尚未确认");
  return {
    ...(await readBackNote(noteId, "edit")),
    uploadedAssetId: result.asset_id as string,
  };
}

async function cancelPending(slot: UploadAnchor, valid: () => boolean) {
  const {
    library_id,
    authorization_version,
    epoch: library_epoch,
    noteId: note_id,
    uploadId,
  } = slot;
  if (!uploadId || !slot.edit_token) return;
  const scope = { library_id, library_epoch, authorization_version };
  checkScope(await connect(), scope);
  if (!library_id || !slot.hash || (await checksum(slot.blob)) !== slot.hash)
    throw Error("原文件摘要不匹配");
  const path = "/uploads/" + uploadId;
  const read = () => api(uploadStatusPath(path, { library_id, library_epoch }, { note_id }));
  let current = await read();
  if (!valid()) throw Error("原占位已变化");
  if (current.state !== "finalized") {
    const result = await submit(path + "/cancel", "POST", {
      ...scope,
      operation_id: uid(),
    });
    if (result.state === "cancelled") return;
    current = await read();
  }
  if (
    current.state !== "finalized" ||
    current.note_id !== note_id ||
    current.sha256 !== slot.hash ||
    current.received_bytes !== slot.size ||
    !current.asset_id
  )
    throw Error("无法核对上传，已保留占用");
  // 已完成的普通附件独立挂在笔记上，取消插入不能解除附件关系。
  if (!slot.mime.startsWith("image/")) return;
  const db = await local;
  const tx = db.transaction(["outbox", "drafts"]);
  const queued = await tx.objectStore("outbox").getAll();
  const drafts = await tx.objectStore("drafts").getAll();
  const link = "asset:" + current.asset_id;
  if (
    !valid() ||
    queued.some(
      (o) =>
        o.library_epoch === library_epoch &&
        o.note_id === note_id &&
        o.body?.markdown?.includes(link),
    ) ||
    drafts.some(
      (d) =>
        d.origin?.library_epoch === library_epoch && d.body?.includes(link),
    )
  )
    throw Error("插入仍在处理或草稿引用原件，已保留占用");
  const result = await submit(path + "/cancel", "POST", {
    ...scope,
    operation_id: uid(),
    note_id,
    asset_id: current.asset_id,
    sha256: slot.hash,
    writer_id: slot.session,
    upload_operation_id: slot.id,
  });
  if (
    result.asset_id !== current.asset_id ||
    result.state !== "finalized" ||
    typeof result.released !== "boolean"
  )
    throw Error("请核对占用解除结果");
}

// The local slot is the serialization point between explicit cancellation,
// another tab retrying the upload, and late completions. Keep uncertain claims.
export async function resolveUploadSlot(
  slot: UploadAnchor,
  cancel: boolean,
  writer: string,
  valid: () => boolean,
  install: () => Promise<boolean>,
) {
  const db = await local,
    key = "upload:" + slot.id;
  const tx = db.transaction("state", "readwrite");
  const current: UploadAnchor | undefined = await tx.store.get(key);
  if (
    !current ||
    current.session !== slot.session ||
    current.epoch !== slot.epoch ||
    current.noteId !== slot.noteId ||
    current.uploadId !== slot.uploadId ||
    current.library_id !== slot.library_id ||
    current.resolution === "inserting" ||
    (!cancel && current.resolution) ||
    !valid()
  )
    throw Error("占位已取消、已变化或插入仍在处理");
  if (cancel && current.edit_token && current.session !== writer)
    throw Error("请由原写入者确认取消");
  current.resolution = cancel ? "cancelling" : "inserting";
  await tx.store.put(current, key);
  await tx.done;
  if (cancel) await cancelPending(current, valid);
  if (!valid()) {
    if (!cancel) {
      delete current.resolution;
      await db.put("state", current, key);
    }
    throw Error("上传位置已变化，未插入原件");
  }
  if (await install()) await db.delete("state", key);
}

type GuardFile = {
  id: string;
  name: string;
  bytes: number;
  sha256: string;
  protected: string[];
};
function guardPrefix(id: string, origin: Origin) {
  return ["ownerHold", origin.library_id, origin.library_epoch, id, ""].join(
    ":",
  );
}
function guardBody(origin: Origin, device: string, writer: string) {
  return {
    ...editGrant(origin),
    expected_revision: origin.base_revision,
    device_id: device,
    writer_id: writer,
    asset_ids: [],
  };
}
export async function protectAssets(
  id: string,
  session: EditSession,
) {
  if (!session.origin || session.noteId !== id) return;
  const db = await local;
  const tx = db.transaction("state", "readwrite");
  const head = await tx.store.get(session.key);
  const origin: Origin = head?.origin || session.origin;
  if (
    origin.library_id !== session.origin.library_id ||
    origin.library_epoch !== session.epoch
  )
    throw Error("知识库已变化，不能登记离线占用");
  const device = await deviceId(tx.store);
  const key = guardPrefix(id, origin) + session.writer;
  const attempt = uid();
  await tx.store.put(attempt, key);
  await tx.done;
  checkScope(boot, origin);
  const result = await write(
    "/notes/" + id + "/draft-assets",
    { ...guardBody(origin, device, session.writer), action: "hold" },
    "PUT",
  );
  if (!result.protected) await forgetGuard(key, attempt);
}
async function forgetGuard(key: string, attempt: string) {
  const tx = (await local).transaction("state", "readwrite");
  if ((await tx.store.get(key)) === attempt) await tx.store.delete(key);
  await tx.done;
}
export async function reviewDeviceAssets(
  note: Note,
  ask: (message: string) => boolean | Promise<boolean>,
) {
  const origin = originalNote(note),
    db = await local;
  await assertSettled(note.id, origin);
  checkScope(await connect(), origin);
  const device = await db.get("state", "device");
  if (!device) throw Error("没有本设备标识，保留所有占用");
  const prefix = guardPrefix(note.id, origin);
  const keys = await db.getAllKeys(
    "state",
    IDBKeyRange.bound(prefix, prefix + "\uffff"),
  );
  const path = "/notes/" + note.id + "/draft-assets";
  const rescanned = new Map<string, string[]>();
  for (const k of keys) {
    const key = String(k),
      attempt = await db.get("state", key);
    if (!attempt) continue;
    const writer = key.slice(prefix.length);
    const body = guardBody(origin, device, writer);
    const preview: { files: GuardFile[]; preview_token: string } = await write(
      path,
      { ...body, action: "preview_release" },
      "PUT",
    );
    if (!preview.files.length) {
      await forgetGuard(key, attempt);
      continue;
    }
    const impact = preview.files
      .map((f) =>
        [
          f.name,
          f.id,
          f.bytes + " 字节",
          f.sha256,
          f.protected.join("、"),
        ].join(" · "),
      )
      .join("\n");
    if (
      !(await ask(
        "解除本设备会话 " +
          writer.slice(-8) +
          " 对以下原件的离线占用？请先确认对应页面和草稿均已同步。解除后会重新检查引用，原件保留。\n" +
          impact,
      ))
    )
      continue;
    await assertSettled(note.id, origin);
    if ((await db.get("state", key)) !== attempt)
      throw Error("占用已更新，请重新核对");
    const result = await write(
      path,
      { ...body, action: "release", preview_token: preview.preview_token },
      "PUT",
    );
    for (const file of result.files) rescanned.set(file.id, file.protected);
    await forgetGuard(key, attempt);
  }
  return [...rescanned].map(
    ([id, reasons]) => id + " · " + (reasons.join("、") || "未发现占用"),
  );
}

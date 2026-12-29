import type { Authorization, LibraryScope } from "./operations";
import { sha256 } from "./sha256";
import { uid } from "./types";

export function describeFile(file: File) {
  return {
    category: file.type.startsWith("image/") ? "image" : "attachment",
    file_name: file.name,
    declared_mime: file.type || "application/octet-stream",
    expected_bytes: file.size,
  };
}

export function uploadStatusPath(
  path: string,
  { library_id, library_epoch }: LibraryScope,
  owner: { note_id: string } | { capture_id: string },
) {
  return path + "?" + new URLSearchParams({ library_id, library_epoch, ...owner });
}

export type UploadAnchor = {
  edit_token?: string;
  resolution?: "inserting" | "cancelling";
  library_id?: string;
  authorization_version?: string;
  id: string;
  name: string;
  size: number;
  mime: string;
  blob: Blob;
  epoch: string;
  noteId: string;
  session: string;
  order: number;
  completion: string;
  uploadId?: string;
  hash?: string;
};
export function anchor(
  file: File,
  epoch: string,
  noteId: string,
  session: string,
  order: number,
  origin?: Omit<Authorization, "library_epoch"> & { edit_token?: string },
): UploadAnchor {
  return {
    edit_token: origin?.edit_token,
    library_id: origin?.library_id,
    authorization_version: origin?.authorization_version,
    id: uid(),
    name: file.name,
    size: file.size,
    mime: file.type,
    blob: file,
    epoch,
    noteId,
    session,
    order,
    completion: uid(),
  };
}
export const marker = (id: string) => "⟦upload:" + id + "⟧";
export const placeholders = (source: string) =>
  Array.from(source.matchAll(/⟦upload:([0-9a-f-]{36})⟧/g), (m) => m[1]);
export function replaceAnchor(
  source: string,
  slot: UploadAnchor,
  noteId: string,
  epoch: string,
  assetId: string | null,
) {
  const text = marker(slot.id);
  if (
    slot.noteId !== noteId ||
    slot.epoch !== epoch ||
    source.indexOf(text) < 0 ||
    source.indexOf(text) !== source.lastIndexOf(text)
  )
    throw Error("上传位置已改变，请在原笔记重新选择位置");
  const name = slot.name.replace(/[\[\]\\\n\r]/g, "");
  const link =
    (slot.mime.startsWith("image/") ? "!" : "") +
    "[" +
    name +
    "](asset:" +
    assetId +
    ")";
  return source.replace(text, () => (assetId ? link : ""));
}
export async function checksum(file: Blob) {
  const bytes = await file.arrayBuffer();
  const digest = crypto.subtle
    ? await crypto.subtle.digest("SHA-256", bytes)
    : sha256(bytes);
  return [...new Uint8Array(digest)]
    .map((n) => n.toString(16).padStart(2, "0"))
    .join("");
}

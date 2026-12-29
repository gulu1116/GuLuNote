import { zipSync, strToU8 } from "fflate";
import type { Note, LibraryData } from "../data/types";
export function downloadUrl(url: string, name: string) {
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  document.body.append(a);
  a.click();
  a.remove();
  return url;
}
export function downloadBlob(blob: Blob, name: string) {
  const url = downloadUrl(URL.createObjectURL(blob), name);
  setTimeout(() => URL.revokeObjectURL(url), 30000);
}
export const safeName = (s: string) =>
  s.replace(/[\\/:*?"<>|\u0000-\u001f]/g, "_").slice(0, 100) || "未命名笔记";
export async function exportNote(note: Note, data: LibraryData) {
  const assets = data.assets.filter((a) => a.noteId === note.id);
  const title = safeName(note.title);
  if (!assets.length) {
    downloadBlob(
      new Blob([note.body], { type: "text/markdown;charset=utf-8" }),
      title + ".md",
    );
    return;
  }
  const files: Record<string, Uint8Array> = {};
  const entries = [];
  const paths = new Map<string, string>();
  for (const a of assets) {
    if (!a.blob) throw Error("附件原文件未缓存，请连接服务后导出");
    const name = `assets/${a.id}-${safeName(a.name)}`;
    entries.push({ id: a.id, name: a.name, path: name });
    files[name] = new Uint8Array(await a.blob.arrayBuffer());
    // Keep the original ZIP path. Escape only Markdown and URL delimiters.
    paths.set(
      a.id,
      name.replace(
        /[ %#&()]/g,
        (c) => "%" + c.charCodeAt(0).toString(16).toUpperCase(),
      ),
    );
  }
  const { exportAssetLinks } = await import("./asset-copy");
  const body = exportAssetLinks(note.body, paths);
  files[title + ".md"] = strToU8(body);
  files["manifest.json"] = strToU8(
    JSON.stringify(
      {
        format: "GuLuNote-note",
        version: 1,
        noteId: note.id,
        assets: entries,
      },
      null,
      2,
    ),
  );
  downloadBlob(
    new Blob([zipSync(files) as Uint8Array<ArrayBuffer>], {
      type: "application/zip",
    }),
    title + ".zip",
  );
}

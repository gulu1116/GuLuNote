import { zipSync, strToU8 } from "fflate";
import type { Note, LibraryData } from "../data/types";
export function downloadBlob(blob: Blob, name: string) {
  const url = URL.createObjectURL(blob),
    a = document.createElement("a");
  a.href = url;
  a.download = name;
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 30000);
}
export const safeName = (s: string) =>
  s.replace(/[\\/:*?"<>|\u0000-\u001f]/g, "_").slice(0, 100) || "未命名笔记";
export async function exportNote(note: Note, data: LibraryData) {
  const assets = data.assets.filter((a) => a.noteId === note.id);
  if (!assets.length) {
    downloadBlob(
      new Blob([note.body], { type: "text/markdown;charset=utf-8" }),
      safeName(note.title) + ".md",
    );
    return;
  }
  const files: Record<string, Uint8Array> = {};
  let body = note.body;
  for (const a of assets) {
    if (!a.blob) throw Error("附件原文件未缓存，请连接服务后导出");
    const name = `assets/${a.id}-${safeName(a.name)}`;
    files[name] = new Uint8Array(await a.blob.arrayBuffer());
    body = body.replaceAll(`asset:${a.id}`, name);
  }
  files[safeName(note.title) + ".md"] = strToU8(body);
  files["manifest.json"] = strToU8(
    JSON.stringify(
      {
        format: "GuLuNote-note",
        version: 1,
        noteId: note.id,
        assets: assets.map((a) => ({
          id: a.id,
          name: a.name,
          path: `assets/${a.id}-${safeName(a.name)}`,
        })),
      },
      null,
      2,
    ),
  );
  downloadBlob(
    new Blob([zipSync(files) as Uint8Array<ArrayBuffer>], {
      type: "application/zip",
    }),
    safeName(note.title) + ".zip",
  );
}

import { idSet } from "./group-by";
import { zipSync, unzipSync, strToU8, strFromU8 } from "fflate";
import { type LibraryData } from "../data/types";
import { downloadBlob } from "./export";
export async function backupBrowser(data: LibraryData) {
  const files: Record<string, Uint8Array> = {};
  for (const a of data.assets) {
    if (!a.blob) throw Error(`附件 ${a.name} 未缓存，无法完成浏览器备份`);
    files[`assets/${a.id}`] = new Uint8Array(await a.blob.arrayBuffer());
  }
  const dto = { ...data, assets: data.assets.map(({ blob, ...a }) => a) };
  files["manifest.json"] = strToU8(
    JSON.stringify(
      {
        format: "gulunote-browser-backup",
        version: 1,
        createdAt: new Date().toISOString(),
        data: dto,
      },
      null,
      2,
    ),
  );
  downloadBlob(
    new Blob([zipSync(files) as Uint8Array<ArrayBuffer>], {
      type: "application/zip",
    }),
    `GuLuNote-浏览器备份-${new Date().toISOString().slice(0, 10)}.zip`,
  );
}
export async function inspectBackup(file: File): Promise<LibraryData> {
  if (file.size > 150 * 1024 * 1024)
    throw Error("备份包超过浏览器恢复的 150 MiB 容量，请使用服务端恢复");
  let expanded = 0;
  const files = unzipSync(new Uint8Array(await file.arrayBuffer()), {
    filter: (entry) => {
      expanded += entry.originalSize;
      if (expanded > 200 * 1024 * 1024)
        throw Error("备份解压后超过浏览器恢复的 200 MiB 容量");
      return true;
    },
  });
  if (!files["manifest.json"]) throw Error("缺少备份清单");
  const manifest = JSON.parse(strFromU8(files["manifest.json"]));
  if (manifest.format !== "gulunote-browser-backup" || manifest.version !== 1)
    throw Error("不是受支持的 GuLuNote 浏览器备份");
  const d = manifest.data as LibraryData;
  if (
    !d ||
    !["notes", "folders", "tasks", "versions", "assets"].every((k) =>
      Array.isArray(d[k as keyof LibraryData]),
    ) ||
    !d.preferences
  )
    throw Error("备份数据不完整");
  if (
    d.notes.some(
      (n) =>
        typeof n.id !== "string" ||
        typeof n.body !== "string" ||
        typeof n.title !== "string" ||
        !Array.isArray(n.tags),
    )
  )
    throw Error("笔记字段不合法");
  if (idSet(d.notes).size !== d.notes.length)
    throw Error("备份包含重复笔记标识");
  for (const a of d.assets) {
    const bytes = files[`assets/${a.id}`];
    if (!bytes || bytes.length !== a.size)
      throw Error(`附件缺失或大小不符：${a.name}`);
    a.blob = new Blob([bytes as Uint8Array<ArrayBuffer>], { type: a.type });
  }
  return d;
}

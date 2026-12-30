import { afterEach, expect, it, vi } from "vitest";
import { strFromU8, unzipSync } from "fflate";
import { seed } from "../src/data/seed";
import { downloadMarkdown, exportNote } from "../src/lib/export";
import { backupBrowser, inspectBackup } from "../src/lib/backup";

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function captureDownloads() {
  const blobs: Blob[] = [];
  vi.spyOn(URL, "createObjectURL").mockImplementation((blob) => {
    if (!(blob instanceof Blob)) throw Error("Expected a file");
    return "blob:" + blobs.push(blob);
  });
  const revokeObjectURL = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
  const link = { href: "", download: "", click: vi.fn(), remove: vi.fn() };
  vi.stubGlobal("document", {
    createElement: () => link,
    body: { append: vi.fn() },
  });
  return { blobs, link, revokeObjectURL };
}

it("keeps draft names, media types and CRLF distinct from version downloads", async () => {
  vi.useFakeTimers();
  const { blobs, link, revokeObjectURL } = captureDownloads();
  const doc = { title: "周/月:计划", body: "原稿📝\r\n\r\nA\n" };
  for (const type of ["", "text/markdown", "text/markdown;charset=utf-8"]) {
    downloadMarkdown(doc, "draft", type);
    expect(link.download).toBe("周_月_计划-草稿.md");
    expect(blobs.at(-1)?.type).toBe(type);
    expect(await blobs.at(-1)?.text()).toBe(doc.body);
  }
  downloadMarkdown(doc, "note");
  expect(link.download).toBe("周_月_计划.md");
  expect(blobs.at(-1)?.type).toBe("");
  expect(link.click).toHaveBeenCalledTimes(4);
  expect(link.remove).toHaveBeenCalledTimes(4);
  vi.advanceTimersByTime(29999);
  expect(revokeObjectURL).not.toHaveBeenCalled();
  vi.advanceTimersByTime(1);
  expect(revokeObjectURL).toHaveBeenCalledTimes(4);
});

it("round-trips browser backup entries in order without serializing their Blob objects", async () => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2027-01-02T23:59:58Z"));
  const { blobs, link } = captureDownloads();
  const data = seed();
  const bytes = new Uint8Array([0, 1, 128, 255]);
  data.assets = ["a", "b"].map((id) => ({
    id, name: id + ".png", type: "image/png", noteId: data.notes[0].id,
    blob: new Blob([bytes], { type: "image/png" }),
    createdAt: data.notes[0].createdAt, size: bytes.length,
  }));
  await backupBrowser(data);
  expect(link.download).toBe("GuLuNote-浏览器备份-2027-01-02.zip");
  expect(blobs[0].type).toBe("application/zip");
  const entries = unzipSync(new Uint8Array(await blobs[0].arrayBuffer()));
  expect(Object.keys(entries)).toEqual(["assets/a", "assets/b", "manifest.json"]);
  expect(entries["assets/a"]).toEqual(bytes);
  const manifest = JSON.parse(strFromU8(entries["manifest.json"]));
  expect(manifest.data.assets[0]).not.toHaveProperty("blob");
  expect(manifest.createdAt).toBe("2027-01-02T23:59:58.000Z");
  const restored = await inspectBackup(new File(blobs, link.download));
  expect(restored.notes).toEqual(data.notes);
  for (const asset of restored.assets) {
    expect(asset.blob?.type).toBe("image/png");
    expect(new Uint8Array(await asset.blob!.arrayBuffer())).toEqual(bytes);
  }
});

it("exports only this note's bytes, with the same paths in Markdown and manifest", async () => {
  vi.useFakeTimers();
  const data = seed(),
    note = data.notes[0];
  note.title = "测/试";
  note.body = "![图](asset:one) [再看](asset:one) [二](asset:two)";
  const { blobs, link, revokeObjectURL } = captureDownloads();

  await exportNote(note, data);
  expect(link.download).toBe("测_试.md");
  expect(await blobs[0].text()).toBe(note.body);
  const file = {
    name: "a:b.png",
    type: "image/png",
    size: 3,
    noteId: note.id,
    createdAt: note.createdAt,
    blob: new Blob([new Uint8Array([0, 255, 7])]),
  };
  data.assets.push(
    { ...file, id: "one" },
    { ...file, id: "other", noteId: data.notes[1].id },
    { ...file, id: "two", blob: undefined },
  );
  await expect(exportNote(note, data)).rejects.toThrow("附件原文件未缓存");
  expect(blobs).toHaveLength(1);
  data.assets[2].blob = new Blob(["abc"]);
  await exportNote(note, data);
  expect(link.download).toBe("测_试.zip");
  const files = unzipSync(new Uint8Array(await blobs[1].arrayBuffer()));
  const a = "assets/one-a_b.png",
    b = "assets/two-a_b.png";
  expect(Object.keys(files)).toEqual([a, b, "测_试.md", "manifest.json"]);
  expect([...files[a]]).toEqual([0, 255, 7]);
  expect(strFromU8(files[b])).toBe("abc");
  expect(strFromU8(files["测_试.md"])).toBe(
    "![图](" + a + ") [再看](" + a + ") [二](" + b + ")",
  );
  expect(JSON.parse(strFromU8(files["manifest.json"]))).toEqual({
    format: "GuLuNote-note",
    version: 1,
    noteId: note.id,
    assets: [
      { id: "one", name: file.name, path: a },
      { id: "two", name: file.name, path: b },
    ],
  });
  expect(note.body).toBe("![图](asset:one) [再看](asset:one) [二](asset:two)");
  expect(link.click).toHaveBeenCalledTimes(2);
  expect(link.remove).toHaveBeenCalledTimes(2);
  vi.advanceTimersByTime(29999);
  expect(revokeObjectURL).not.toHaveBeenCalled();
  vi.advanceTimersByTime(1);
  expect(revokeObjectURL.mock.calls).toEqual([["blob:1"], ["blob:2"]]);
});

it("exports only complete destinations, keeping code, titles, plain text and CRLF byte-for-byte", async () => {
  vi.useFakeTimers();
  const { blobs } = captureDownloads();
  const data = seed();
  const note = data.notes[0];
  const example = "[示例](asset:one)";
  const text = (first: string, second: string) =>
    [
      "原文 asset:one",
      `[![图](${first})](<${second}> "${example}")`,
      "",
      `[\`${example}\`](${first}) ${example.replace("one", "one-more")}`,
      "",
      "~~~md",
      example,
      "~~~",
      "",
      "[附件][x]",
      "",
      `[x]: <${first}> "asset:one"`,
    ].join("\r\n");
  note.title = "观测";
  note.body = text("asset:one", "asset:one2");
  for (const id of ["one", "one2"])
    data.assets.push({
      id,
      name: "资料.bin",
      noteId: note.id,
      type: "application/octet-stream",
      size: id.length,
      createdAt: note.createdAt,
      blob: new Blob([id]),
    });
  await exportNote(note, data);
  const files = unzipSync(new Uint8Array(await blobs[0].arrayBuffer()));
  const a = "assets/one-资料.bin",
    b = "assets/one2-资料.bin";
  expect(strFromU8(files["观测.md"])).toBe(text(a, b));
  expect(strFromU8(files[a])).toBe("one");
  expect(strFromU8(files[b])).toBe("one2");
  expect(note.body).toBe(text("asset:one", "asset:one2"));
});

it("preserves ZIP member names and encodes Markdown path delimiters", async () => {
  vi.useFakeTimers();
  const { blobs } = captureDownloads();
  const data = seed();
  const note = data.notes[0];
  note.title = "原稿";
  note.body = "[附件](asset:one)";
  data.assets.push({
    id: "one",
    name: "记录 #1 (100%&).txt",
    noteId: note.id,
    type: "text/plain",
    size: 3,
    createdAt: note.createdAt,
    blob: new Blob(["abc"]),
  });
  await exportNote(note, data);
  const files = unzipSync(new Uint8Array(await blobs[0].arrayBuffer()));
  const url = "assets/one-记录%20%231%20%28100%25%26%29.txt";
  expect(strFromU8(files["原稿.md"])).toBe(`[附件](${url})`);
  expect(strFromU8(files[decodeURIComponent(url)])).toBe("abc");
  expect(JSON.parse(strFromU8(files["manifest.json"])).assets[0].path).toBe(
    decodeURIComponent(url),
  );
});

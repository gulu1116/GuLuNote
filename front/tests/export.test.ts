import { afterEach, expect, it, vi } from "vitest";
import { strFromU8, unzipSync } from "fflate";
import { seed } from "../src/data/seed";
import { exportNote } from "../src/lib/export";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

it("exports only this note's bytes, with the same paths in Markdown and manifest", async () => {
  vi.useFakeTimers();
  const data = seed(),
    note = data.notes[0];
  note.title = "测/试";
  note.body = "![图](asset:one) [再看](asset:one) [二](asset:two)";
  const blobs: Blob[] = [];
  const revokeObjectURL = vi.fn();
  vi.stubGlobal("URL", {
    createObjectURL: (blob: Blob) => "blob:" + blobs.push(blob),
    revokeObjectURL,
  });
  const link = { href: "", download: "", click: vi.fn(), remove: vi.fn() };
  vi.stubGlobal("document", {
    createElement: () => link,
    body: { append: vi.fn() },
  });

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

import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { IDBFactory } from "fake-indexeddb";
import "fake-indexeddb/auto";

beforeEach(() => {
  vi.resetModules();
  vi.stubGlobal("indexedDB", new IDBFactory());
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it("exports drafts and their outbox from one snapshot during a concurrent save", async () => {
  const { exportLocalDrafts } = await import("../src/data/drafts");
  const db = await (await import("../src/data/note-cache")).local;
  const key = "epoch:writer:note";
  const draft = { title: "未同步", body: "编辑中", seq: 2, updatedAt: 3 };
  const operation = { operation_id: "op", key, body: { markdown: draft.body } };
  await db.put("drafts", draft, key);
  await db.put("outbox", operation);
  const read = IDBObjectStore.prototype.getAll;
  let saving: Promise<void> | undefined;
  vi.spyOn(IDBObjectStore.prototype, "getAll").mockImplementation(function (
    this: IDBObjectStore, ...args
  ) {
    const result = read.apply(this, args);
    if (this.name === "drafts" && !saving) {
      // 另一页面的保存回执在导出读取草稿时到达，原子清除草稿和待同步请求。
      const tx = db.transaction(["drafts", "outbox"], "readwrite");
      saving = tx.done;
      void tx.objectStore("drafts").delete(key);
      void tx.objectStore("outbox").delete(operation.operation_id);
    }
    return result;
  });
  const snapshot = await exportLocalDrafts();
  expect(saving).toBeDefined();
  await saving;
  expect(snapshot).toEqual({
    drafts: [{ ...draft, key, epoch: "epoch", noteId: "note" }],
    outbox: [operation],
  });
  expect(await exportLocalDrafts()).toEqual({ drafts: [], outbox: [] });
});

it("recovers the first newest matching key and keeps foreign and unrelated drafts available", async () => {
  const { draftGet, listDrafts, assertSettled } = await import("../src/data/drafts");
  const db = await (await import("../src/data/note-cache")).local;
  const origin = {
    library_id: "lib",
    library_epoch: "e",
    authorization_version: "1",
    edit_token: "token",
    base_revision: "2",
    base_content_hash: "hash",
  };
  await db.put("state", origin, "bootstrap");
  const other = { ...origin, library_id: "other" };
  const first = { title: "旧格式", body: "甲", updatedAt: 3 };
  await db.put("drafts", { ...first, body: "乙", origin }, "e:B:n");
  await db.put("drafts", first, "e:A:n");
  await db.put("drafts", { ...first, updatedAt: 1 }, "e:0:n");
  for (const key of ["e:A:nn", "eg:A:n", "e:A:xn", "e:Z:n", "old:A:n"])
    await db.put("drafts", { ...first, updatedAt: 9, origin: key === "e:Z:n" ? other : origin }, key);
  expect(await draftGet("n")).toEqual({ ...first, key: "e:A:n", recovered: true });
  await expect(assertSettled("n", origin)).rejects.toThrow("草稿");
  for (const key of ["e:A:n", "e:B:n", "e:0:n"]) await db.delete("drafts", key);
  expect(await draftGet("n")).toBeUndefined();
  await assertSettled("n", origin);
  expect(await listDrafts()).toHaveLength(5);
  expect((await draftGet("n", "old")).key).toBe("old:A:n");
  const operation = { operation_id: "queued", note_id: "n", library_epoch: "e" };
  await db.put("outbox", { ...operation, body: other });
  await assertSettled("n", origin);
  await db.put("outbox", { ...operation, body: origin });
  await expect(assertSettled("n", origin)).rejects.toThrow("待同步请求");
});

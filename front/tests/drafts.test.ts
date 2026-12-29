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
  const { exportLocalDrafts } = await import("../src/data/server");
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

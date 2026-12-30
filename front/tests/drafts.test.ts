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

it("walks legacy and current draft keys in one snapshot while another tab clears them", async () => {
  const { local, scanStore } = await import("../src/data/note-cache");
  const db = await local;
  const tx = db.transaction("drafts", "readwrite");
  for (let i = 0; i < 260; i++)
    await tx.store.put({ key: "stale", body: String(i) }, i < 130 ? i : ["e", i]);
  await tx.done;

  const bodies: string[] = [];
  let clear: Promise<void> | undefined;
  await scanStore(db.transaction("drafts").store, (row) => {
    clear ??= db.clear("drafts");
    bodies.push(row.body);
  });
  expect(bodies).toEqual(Array.from({ length: 260 }, (_, i) => String(i)));
  await clear;
  expect(await db.count("drafts")).toBe(0);
});

it("stops on the first conflict in key order and refuses to discard a late in-flight edit", async () => {
  const { local, scanStore } = await import("../src/data/note-cache");
  const { discardDraft } = await import("../src/data/edit-session");
  const db = await local;
  const key = "e:w:n";
  const draft = { key, session: "w", seq: 2, body: "本机新输入" };
  await db.put("drafts", draft, key);
  const row = {
    key, library_epoch: "e", note_id: "n", body: { writer_id: "w", client_seq: "1" },
  };
  const tx = db.transaction("outbox", "readwrite");
  await tx.store.put({ ...row, operation_id: "z", sent: true });
  for (let i = 0; i < 260; i++)
    await tx.store.put({ key: "other", operation_id: "b" + i });
  await tx.store.put({ ...row, operation_id: "a" });
  await tx.done;
  const check = vi.fn((op) => op.key === key);
  const first = await scanStore(db.transaction("outbox").store, check);
  expect(first.operation_id).toBe("a");
  expect(check).toHaveBeenCalledOnce();
  await expect(discardDraft(key, 2)).rejects.toThrow("存在未决请求");
  expect(await db.get("drafts", key)).toEqual(draft);
  expect(await db.count("outbox")).toBe(262);
  await db.delete("outbox", "z");
  await discardDraft(key, 2);
  expect(await db.get("drafts", key)).toBeUndefined();
  expect(await db.count("outbox")).toBe(260);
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

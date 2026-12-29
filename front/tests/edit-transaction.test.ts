import "fake-indexeddb/auto";
import { IDBFactory } from "fake-indexeddb";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { seed } from "../src/data/seed";

beforeEach(() => {
  vi.resetModules();
  vi.stubGlobal("indexedDB", new IDBFactory());
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it.each(["schedule", "discard", "receipt", "relink", "missing head"])(
  "rolls back the entire local edit transaction on a failed %s",
  async (stage) => {
    const { openEditor, persist, acknowledge, discardDraft } = await import(
      "../src/data/edit-session"
    );
    const db = await (await import("../src/data/note-cache")).local;
    const origin = {
      library_id: "lib",
      library_epoch: "e",
      authorization_version: "1",
      edit_token: "t1",
      base_revision: "1",
      base_content_hash: "h1",
    };
    const editor = openEditor({ ...seed().notes[0], libraryEpoch: "e", origin });
    const { key } = editor;
    const input = { title: "未同步", body: "不能丢失本机草稿" };
    await persist(editor, input);
    let attempt: () => Promise<unknown>;
    if (stage === "schedule") {
      attempt = () => persist(editor, input, true);
    } else {
      const id = await persist(editor, input, true);
      if (stage === "discard") {
        attempt = () => discardDraft(key, editor.seq);
      } else {
        const op = { ...(await db.get("outbox", id!)), sent: true };
        await db.put("outbox", op);
        await db.put("state", { token: "lease" }, "sender");
        if (stage === "missing head") await db.delete("state", key);
        const response = {
          ...origin,
          id: editor.noteId,
          writer_id: editor.writer,
          operation_id: id,
          accepted_client_seq: String(editor.seq),
          revision: "2",
          content_hash: "h2",
          edit_token: "t2",
        };
        if (stage === "relink") {
          for (let i = 0; i < 35; i++) await persist(editor, input, false);
        }
        attempt = () => acknowledge(op, response, "lease");
      }
    }
    const snapshot = async () => ({
      draft: await db.get("drafts", key),
      head: await db.get("state", key),
      queue: await db.getAll("outbox"),
    });
    const before = await snapshot();
    expect(before.draft.body).toBe(input.body);
    const put = IDBObjectStore.prototype.put;
    if (stage !== "missing head")
      vi.spyOn(IDBObjectStore.prototype, "put").mockImplementation(function (
        this: IDBObjectStore, value, id,
      ) {
        if (stage === "relink" && this.name === "outbox" && value.body.client_seq === "36")
          throw new DOMException("relink failed", "QuotaExceededError");
        if (stage !== "relink" && this.name === "state" && id === key)
          throw new DOMException("write failed", "QuotaExceededError");
        return put.call(this, value, id);
      });
    await expect(attempt()).rejects.toThrow(
      stage === "missing head" ? undefined : stage === "relink" ? "relink failed" : "write failed",
    );
    expect(await snapshot()).toEqual(before);
  },
);

it("commits the isolated draft before reporting an unavailable original", async () => {
  const { openEditor, persist } = await import("../src/data/edit-session");
  const db = await (await import("../src/data/note-cache")).local;
  const editor = openEditor({ ...seed().notes[0], libraryEpoch: "e", origin: undefined });
  const input = { title: "本机草稿", body: "尚未取得原始凭据" };
  await expect(persist(editor, input, true)).rejects.toThrow("缺少原读取，草稿已隔离");
  expect(await db.get("drafts", editor.key)).toMatchObject({ ...input, seq: 1 });
  expect(await db.get("state", editor.key)).toBeUndefined();
  expect(await db.count("outbox")).toBe(0);
});

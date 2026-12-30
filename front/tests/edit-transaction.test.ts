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

it("sorts across all outbox pages and rechecks queued bodies before sending", async () => {
  const { local } = await import("../src/data/note-cache");
  const { flush } = await import("../src/data/outbox");
  const db = await local;
  const origin = { library_id: "L", library_epoch: "e", authorization_version: "1" };
  const boot = { ...origin, capabilities: { note_recovery_v1: true } };
  const connect = vi.spyOn(await import("../src/data/session"), "connect").mockResolvedValue(boot);
  const rows = Array.from({ length: 99 }, (_, i) => {
    const id = String(i).padStart(3, "0");
    return {
      key: "e:w:" + id, note_id: id, operation_id: id, library_epoch: "e",
      created_at: i % 3, sent: false,
      body: {
        ...origin, operation_id: id, writer_id: "w", client_seq: String(11 - (i % 10)),
        edit_token: "edit", base_content_hash: "base", markdown: id,
      },
    };
  });
  const tx = db.transaction("outbox", "readwrite");
  for (const row of rows.slice().reverse()) await tx.store.put(row);
  await tx.done;
  const order = rows.slice().sort((a, b) =>
    a.created_at - b.created_at || Number(a.body.client_seq) - Number(b.body.client_seq),
  );
  const sent: string[] = [];
  const last = order.at(-1)!;
  vi.spyOn(await import("../src/data/requests"), "submit")
    .mockImplementation(async (_path, _method, body) => {
      sent.push(body.markdown);
      if (sent.length === 1 && body.operation_id === order[0].operation_id)
        await db.put("outbox", { ...last, body: { ...last.body, markdown: "重读" } });
      throw Object.assign(Error("conflict"), { status: 409 });
    });
  const affected = new Set<string>();
  expect(await flush({ epoch: "e", affected })).toBe(0);
  expect([...affected]).toEqual(rows.map((row) => row.note_id));
  expect(sent).toEqual([...order.slice(0, -1).map((row) => row.note_id), "重读"]);
  expect((await db.getAll("outbox")).every((row) => row.blocked_reason === "conflict")).toBe(true);

  expect(connect).toHaveBeenCalledTimes(rows.length);
  // Another tab makes one middle row eligible while the initial refresh is pending.
  sent.length = 0;
  const middle = order[50];
  connect.mockClear().mockImplementationOnce(async () => {
    await db.put("outbox", middle);
    return boot;
  });
  await flush();
  expect(sent).toEqual([middle.body.markdown]);
  expect(connect).toHaveBeenCalledTimes(3);
  expect((await db.get("outbox", middle.operation_id)).blocked_reason).toBe("conflict");
  const before = await db.getAll("outbox");
  connect.mockClear().mockResolvedValueOnce(boot).mockRejectedValueOnce(Error("offline"));
  await expect(flush()).rejects.toThrow("offline");
  expect(connect).toHaveBeenCalledTimes(2);
  expect(await db.getAll("outbox")).toEqual(before);
  expect(await db.get("state", "sender")).toBeUndefined();
});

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

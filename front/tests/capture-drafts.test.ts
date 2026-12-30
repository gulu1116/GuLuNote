import "fake-indexeddb/auto";
import { openDB } from "idb";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import {
  draft,
  finishDraft,
  freeze,
  pending,
  pendingCount,
  settleDay,
  removePendingFile,
  send,
  saveDraft,
  type Input,
} from "../src/data/capture-store";

const api = vi.hoisted(() => vi.fn());
vi.mock("../src/data/session", async (load) => {
  const session = await load<typeof import("../src/data/session")>();
  const boot = {
    library_id: "library",
    library_epoch: "epoch",
    authorization_version: "access",
    capabilities: { capture_enabled: true },
  };
  session.restoreSession(boot);
  return { ...session, api, connect: async () => boot };
});

const empty: Input = { markdown: "", files: [] };
beforeEach(() => {
  vi.stubGlobal("window", new EventTarget());
});
afterEach(() => {
  api.mockReset();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it.each(["submit", "clear"])(
  "does not erase a later capture draft on %s",
  async (mode) => {
    const first = { ...empty, markdown: "first", draftVersion: "first" };
    const other = { ...empty, markdown: "other", draftVersion: "peer" };
    await saveDraft(mode, first, empty);
    await saveDraft(mode, other, first);
    if (mode === "submit") {
      const row = freeze(first, "UTC", true);
      await finishDraft(mode, first, row);
      expect(await pending()).toContainEqual(row);
      expect(row).not.toHaveProperty("draftVersion");
    } else await saveDraft(mode, empty, first);
    expect(await draft(mode)).toEqual(other);
    await saveDraft(mode, empty, other);
    expect(await draft(mode)).toBeUndefined();
  },
);

it("retains another draft with identical text and file metadata", async () => {
  const file = (text: string) =>
    new File([text], "same.txt", { lastModified: 1 });
  const first = { markdown: "same", files: [file("one")], draftVersion: "a" };
  const second = { markdown: "same", files: [file("two")], draftVersion: "b" };
  await saveDraft("files", first, empty);
  await saveDraft("files", second, first);
  await finishDraft("files", first, freeze(first, "UTC", false));
  const retained = await draft("files");
  expect(await retained?.files[0].text()).toBe("two");
});

it("consumes the matching v0.8.8 draft and preserves an older client's edits", async () => {
  const input = { ...empty, markdown: "legacy" };
  await saveDraft("legacy", input, empty);
  const revised = { ...input, markdown: "new" };
  await saveDraft("legacy", revised, input);
  await finishDraft("legacy", input, freeze(input, "UTC", true));
  expect(await draft("legacy")).toEqual(revised);
  await finishDraft("legacy", revised, freeze(revised, "UTC", true));
  expect(await draft("legacy")).toBeUndefined();
});

it("protects a legacy file if another old window replaces it with the same metadata", async () => {
  const legacy = (value: string) => ({
    ...empty,
    files: [new File([value], "old.txt", { lastModified: 5 })],
  });
  await saveDraft("old-file", legacy("abc"), empty);
  const shown = (await draft("old-file"))!;
  await saveDraft("old-file", legacy("xyz"), empty);
  await finishDraft("old-file", shown, freeze(shown, "UTC", false));
  const updated = (await draft("old-file"))!;
  expect(await updated.files[0].text()).toBe("xyz");
  const row = freeze(updated, "UTC", false);
  await finishDraft("old-file", updated, row);
  expect(await draft("old-file")).toBeUndefined();
  const stored = (await pending()).find(
    (p) => p.capture_id === row.capture_id,
  )!;
  expect(await stored.files[0].file.text()).toBe("xyz");
});

it("rolls back draft removal when the queued id is already in use", async () => {
  const input = { markdown: "keep", files: [], draftVersion: "v" };
  const row = freeze(input, "UTC", false);
  await finishDraft("duplicate", input, row);
  await saveDraft("duplicate", input, empty);
  await expect(finishDraft("duplicate", input, row)).rejects.toMatchObject({
    name: "ConstraintError",
  });
  expect(await draft("duplicate")).toEqual(input);
});

it("keeps the old file readable if adding its local marker fails", async () => {
  const input = { ...empty, files: [new File(["ok"], "old.txt")] };
  await saveDraft("quota", input, empty);
  vi.spyOn(IDBObjectStore.prototype, "put").mockImplementationOnce(() => {
    throw new DOMException("full", "QuotaExceededError");
  });
  const shown = (await draft("quota"))!;
  expect(await shown.files[0].text()).toBe("ok");
  await finishDraft("quota", shown);
  expect(await (await draft("quota"))?.files[0].text()).toBe("ok");
});

it("does not expose a queued capture when draft deletion throws", async () => {
  const input = { ...empty, markdown: "atomic", draftVersion: "v" };
  const row = freeze(input, "UTC", false);
  await saveDraft("atomic", input, empty);
  vi.spyOn(IDBObjectStore.prototype, "delete").mockImplementationOnce(() => {
    throw Error("delete failed");
  });
  await expect(finishDraft("atomic", input, row)).rejects.toThrow(
    "delete failed",
  );
  expect(await draft("atomic")).toEqual(input);
  expect(await pending()).not.toContainEqual(row);
});

it.each([
  ["send", "replaced"],
  ["remove", "replaced"],
  ["send", "consumed"],
  ["remove", "consumed"],
])(
  "rechecks a late %s response when a peer has %s the capture without Web Locks",
  async (action, state) => {
    vi.stubGlobal("navigator", {});
    const input = {
      markdown: "kept",
      files: [new File(["A"], "a"), new File(["B"], "b")],
    };
    const row = freeze(input, "UTC", false);
    await finishDraft(action, input, row);
    const peer = await openDB("gulunote-capture-v1");
    try {
      const result = { id: row.capture_id };
      api
        .mockResolvedValue({ state: "unknown" })
        .mockImplementationOnce(async () => {
          if (state === "consumed")
            await peer.delete("pending", row.capture_id);
          else
            await peer.put("pending", {
              ...row,
              operation_id: "peer",
              files: [row.files[0]],
            });
          return action === "send"
            ? { state: "committed", result }
            : { state: "unknown" };
        });
      const response =
        action === "send" ? send(row) : removePendingFile(row, row.files[0]);
      if (action === "send" && state === "consumed")
        await expect(response).resolves.toEqual(result);
      else await expect(response).rejects.toThrow("待发记录已变化，请重新核对");
      const saved = await peer.get("pending", row.capture_id);
      if (state === "consumed") expect(saved).toBeUndefined();
      else {
        expect(saved.operation_id).toBe("peer");
        expect(saved.files).toHaveLength(1);
        expect(await saved.files[0].file.text()).toBe("A");
      }
    } finally {
      peer.close();
    }
  },
);

it.each(["version", "feature", "library", "epoch"])(
  "preserves a capture through a %s change and looks up only eligible receipts",
  async (change) => {
    const { connect } = await import("../src/data/session");
    const boot = await connect();
    const previous = structuredClone(boot);
    const request = vi.fn((_: string, action: () => Promise<unknown>) => action());
    vi.stubGlobal("navigator", { locks: { request } });
    const input = { markdown: "keep", files: [new File(["content"], "f")] };
    const row = freeze(input, "UTC", false);
    await finishDraft(change, input, row);
    const sameLibrary = change === "version" || change === "feature";
    try {
      if (change === "version") boot.authorization_version = "changed";
      if (change === "feature") boot.capabilities.capture_enabled = false;
      if (change === "library") boot.library_id = "other";
      if (change === "epoch") boot.library_epoch = "restored";
      await expect(removePendingFile(row, row.files[0])).rejects.toThrow("授权或笔记库已变化");
      expect(api).not.toHaveBeenCalled();
      api.mockResolvedValueOnce({ state: "unknown" });
      await expect(send(row)).rejects.toThrow(sameLibrary ? "原授权已失效" : "笔记库已变化");
      expect(api).toHaveBeenCalledTimes(sameLibrary ? 1 : 0);
      if (sameLibrary) {
        const result = { id: row.capture_id };
        api.mockResolvedValueOnce({ state: "committed", result });
        const started = send(row);
        expect(send(row)).toBe(started);
        await expect(removePendingFile(row, row.files[0])).rejects.toThrow("上传处理中");
        await expect(started).resolves.toEqual(result);
        expect(api).toHaveBeenCalledTimes(2);
      }
      expect(request.mock.calls.map(([name]) => name)).toEqual(
        Array(sameLibrary ? 3 : 2).fill("capture:" + row.capture_id),
      );
    } finally {
      Object.assign(boot, previous);
    }
    const saved = (await pending()).find((x) => x.capture_id === row.capture_id);
    if (sameLibrary) expect(saved).toBeUndefined();
    else expect(await saved?.files[0].file.text()).toBe("content");
  },
);

it("changes the operation only after removing a pending file", async () => {
  vi.stubGlobal("navigator", {});
  const input = {
    ...empty,
    files: [new File(["A"], "a"), new File(["B"], "b")],
  };
  const row = freeze(input, "UTC", false);
  await finishDraft("local", input, row);
  api.mockResolvedValue({ state: "unknown" });
  await removePendingFile(row, row.files[0]);
  const latest = (await pending()).find(
    (x) => x.capture_id === row.capture_id,
  )!;
  expect(latest.operation_id).not.toBe(row.operation_id);
  expect(await latest.files[0].file.text()).toBe("B");
  await expect(send(row)).rejects.toThrow("待发记录已变化");
  expect(api).toHaveBeenCalledTimes(2);
  await removePendingFile(latest, latest.files[0]);
  expect((await pending()).some((x) => x.capture_id === row.capture_id)).toBe(
    false,
  );
});

it("counts this library across epochs and waits only for its outstanding journal sends", async () => {
  await pending();
  const db = await openDB("gulunote-capture-v1");
  const start = freeze({ ...empty, markdown: "first" }, "UTC", false);
  const rows = ["journal", "timeline", "other day", "other library", "done", "old"].map(
    (kind, index) => ({
      ...start,
      capture_id: kind,
      captured_at: String(9 - index),
      day_key: kind === "other day" ? "yesterday" : "today",
      timeline_only: kind === "timeline",
      origin: {
        ...start.origin,
        library_id: kind === "other library" ? "peer" : "library",
        library_epoch: kind === "old" ? "before" : "epoch",
      },
    }),
  );
  const releases: (() => void)[] = [];
  vi.stubGlobal("navigator", {
    locks: { request: () => new Promise<void>((done) => releases.push(done)) },
  });
  try {
    await db.clear("pending");
    for (const row of rows) await db.put("pending", row);
    const attempts = rows.map(send);
    await db.delete("pending", "done");
    expect(await pendingCount()).toBe(4);
    expect((await pending()).map((row) => row.capture_id)).toEqual([
      "old", "other day", "timeline", "journal",
    ]);
    const settle = vi.spyOn(Promise, "allSettled").mockResolvedValueOnce([]);
    await settleDay("today");
    const waits = Array.from(settle.mock.calls[0][0]);
    expect(waits).toHaveLength(2);
    expect(waits).toContain(attempts[0]);
    expect(waits).toContain(attempts[5]);
  } finally {
    for (const release of releases) release();
    db.close();
  }
});

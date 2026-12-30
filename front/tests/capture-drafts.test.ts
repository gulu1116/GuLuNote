import "fake-indexeddb/auto";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import {
  draft,
  finishDraft,
  freeze,
  pending,
  saveDraft,
  type Input,
} from "../src/captures/client";

vi.mock("../src/data/session", () => ({
  libraryScope: () => "library.epoch",
  getAuthorizationVersion: () => "access",
}));

const empty: Input = { markdown: "", files: [] };
beforeEach(() => {
  vi.stubGlobal("window", new EventTarget());
});
afterEach(() => {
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

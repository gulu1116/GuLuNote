import { expect, test } from "vitest";
import {
  registerPendingEditor,
  savePendingEditor,
} from "../src/data/pending-editor";

test("metadata waits for the mounted editor and propagates a failed save", async () => {
  let release!: () => void;
  const pending = new Promise<void>((resolve) => {
    release = resolve;
  });
  const unmount = registerPendingEditor("note", () => pending);
  let completed = false;
  const result = savePendingEditor("note").then(() => {
    completed = true;
  });
  await Promise.resolve();
  expect(completed).toBe(false);
  release();
  await result;
  unmount();
  const remove = registerPendingEditor("note", async () => {
    throw Error("保存失败，正文保留");
  });
  await expect(savePendingEditor("note")).rejects.toThrow("保存失败");
  remove();
});

test("an older editor cleanup cannot remove the replacement editor", async () => {
  let currentSaved = false;
  const old = registerPendingEditor("same-note", async () => {});
  const current = registerPendingEditor("same-note", async () => {
    currentSaved = true;
  });
  old();
  await savePendingEditor("same-note");
  expect(currentSaved).toBe(true);
  current();
});

test("prepareLeave reports confirmed, local and blocked editors separately", async () => {
  const { registerLeaveGuard, prepareLeave } = await import(
    "../src/data/pending-editor"
  );
  const cleanup = [
    registerLeaveGuard("A", async () => "confirmed"),
    registerLeaveGuard("B", async () => "local"),
    registerLeaveGuard("C", async () => {
      throw Error("Storage unavailable");
    }),
  ];
  expect(await prepareLeave("navigation")).toEqual([
    { noteId: "A", status: "confirmed" },
    { noteId: "B", status: "local" },
    { noteId: "C", status: "needs-action" },
  ]);
  cleanup.forEach((fn) => fn());
});

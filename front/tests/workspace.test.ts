import { it, expect, vi, beforeEach } from "vitest";
import "fake-indexeddb/auto";
import { workspace, remember, shortcut } from "../src/data/workspace";
import { startup } from "../src/components/WorkspaceRoute";
import { defaultPreferences } from "../src/data/types";
import { startTreeDrag } from "../src/lib/tree-drag";
import { newNote } from "../src/lib/domain";
import { local } from "../src/data/note-cache";
vi.mock("../src/data/session", () => ({
  libraryScope: () => "library.epoch",
  getLibraryEpoch: () => "epoch",
  api: async (path: string) => {
    if (path === "/ai/collections")
      return { items: [{ id: "actual", name: "same name" }] };
    throw Error("unexpected request");
  },
}));
const empty = {
  folders: [],
  assets: [],
  tasks: [],
  notes: [],
  versions: [],
  preferences: defaultPreferences,
};
beforeEach(() => {
  const values = new Map();
  vi.stubGlobal("localStorage", {
    getItem: (k: string) => values.get(k),
    setItem: (k: string, v: string) => values.set(k, v),
  });
  vi.stubGlobal("window", { dispatchEvent: vi.fn() });
});
it("resolves stable collection IDs and retains missing startup targets for repair", async () => {
  expect(await startup(empty, false)).toBe("/home");
  remember({ start: "collection:actual" });
  expect(await startup(empty, false)).toBe("/knowledge?collection=actual");
  remember({ start: "collection:removed" });
  await expect(startup(empty, false)).rejects.toThrow("失效");
  expect(workspace().start).toBe("collection:removed");
});
it("prioritizes current epoch conflicts over the chosen landing page", async () => {
  remember({ start: "planner" });
  const db = await local;
  await db.put("outbox", {
    operation_id: "old",
    library_epoch: "old",
    note_id: "missing",
    blocked_reason: "conflict",
  });
  expect(await startup(empty, false)).toBe("/planner?view=day");
  await db.put("outbox", {
    operation_id: "current",
    library_epoch: "epoch",
    note_id: "changed",
    blocked_reason: "conflict",
  });
  expect(await startup(empty, false)).toBe("/notes/changed");
});
it("keeps later choices out of preset undo and excludes IME and reserved shortcuts", () => {
  remember({
    planner: false,
    knowledge: false,
    undo: { planner: true, knowledge: true },
  });
  remember({ planner: true });
  expect(workspace().undo).toEqual({ knowledge: true });
  const key = { ctrlKey: true, shiftKey: true, key: "L" } as KeyboardEvent;
  expect(shortcut(key)).toBe("Ctrl+Shift+L");
  expect(shortcut({ ...key, isComposing: true } as KeyboardEvent)).toBe("");
  expect(shortcut({ ...key, key: "K" } as KeyboardEvent)).toBe("");
});

it("retains navigation, tree and tools preferences when changing the startup page", () => {
  const options = {
    hiddenNav: ["/activity"],
    hiddenTree: { work: ["chapter-2"] },
    foldedTools: ["更多入口"],
    toolTab: "收藏" as const,
    actions: ["/reports"],
  };
  remember(options);
  remember({ start: "home" });
  expect(workspace()).toMatchObject(options);
});

it("keeps the dragged revision local and puts only the identity on a native drag", () => {
  const setData = vi.fn();
  const transfer = { setData } as unknown as DataTransfer;
  const note = newNote("n", "work", "f", { body: "private text" });
  const current = { current: note };
  startTreeDrag(transfer, note, current);
  expect(current.current).toBe(note);
  expect(transfer.effectAllowed).toBe("move");
  startTreeDrag(transfer, "f", current);
  expect(current.current).toBeUndefined();
  expect(setData.mock.calls).toEqual([
    ["application/x-gulunote-tree", '{"kind":"note","id":"n"}'],
    ["application/x-gulunote-tree", '{"kind":"folder","id":"f"}'],
  ]);
});

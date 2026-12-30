import "fake-indexeddb/auto";
import { IDBFactory } from "fake-indexeddb";
import { expect, it, vi } from "vitest";

it.each(["device", "cursor", "command", "file", "commit"] as const)(
  "surfaces a failed %s request once and keeps the previous state",
  async (stage) => {
    vi.resetModules();
    vi.stubGlobal("indexedDB", new IDBFactory());
    try {
      const { invalidateCursor, local } = await import("../src/data/note-cache");
      const { mergeDevice, readDevice } = await import("../src/data/device-settings");
      const { loadLibrary, execute, uploadAsset } = await import("../src/data/repository");
      const db = await local;
      const before = await loadLibrary();
      const previous = await readDevice();
      const cursor = { epoch: "e", cursor: "3" };
      await db.put("state", cursor, "sync_cursor");

      // The failed request and tx.done both reject. A second unhandled rejection fails Vitest.
      const proto = IDBObjectStore.prototype;
      const put = proto.put, remove = proto.delete;
      const abort = (request: IDBRequest<any>) => {
        const cancel = () => request.transaction!.abort();
        if (stage === "commit") request.addEventListener("success", cancel);
        else queueMicrotask(cancel);
        return request;
      };
      vi.spyOn(proto, "put").mockImplementationOnce(function (this: IDBObjectStore, value, key) {
        return abort(put.call(this, value, key));
      });
      vi.spyOn(proto, "delete").mockImplementationOnce(function (this: IDBObjectStore, key) {
        return abort(remove.call(this, key));
      });
      const preferences = { ...before.preferences, toc: !previous.toc };
      const attempt = {
        device: () => mergeDevice(preferences, before.preferences),
        cursor: () => invalidateCursor("e", cursor.cursor),
        command: () => execute({ type: "preferences", preferences }),
        commit: () => execute({ type: "preferences", preferences }),
        file: () => uploadAsset(before.notes[0].id, new File(["file"], "one.txt")),
      }[stage];
      await expect(attempt()).rejects.toMatchObject({ name: "AbortError" });
      expect(await db.get("state", "sync_cursor")).toEqual(cursor);
      expect(await readDevice()).toEqual(previous);
      expect(await loadLibrary()).toEqual(before);
    } finally {
      vi.restoreAllMocks();
      vi.unstubAllGlobals();
    }
  },
);

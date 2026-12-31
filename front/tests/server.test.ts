let openEditor: typeof import("../src/data/edit-session").openEditor;
import { beforeEach, expect, it, vi } from "vitest";
import { IDBFactory } from "fake-indexeddb";
import "fake-indexeddb/auto";
vi.mock("../src/lib/scope-preview", async (load) => ({
  ...(await load<typeof import("../src/lib/scope-preview")>()),
  confirmScope: async () => window.confirm("核对本次发送"),
}));

// A fresh page needs a new module graph, including a distinct writer and in-flight state.
async function loadClient() {
  return {
    ...(await import("../src/data/server")),
    ...(await import("../src/data/session")),
    ...(await import("../src/data/listing")),
    ...(await import("../src/data/requests")),
    ...(await import("../src/data/ai")),
    ...(await import("../src/data/jobs")),
    ...(await import("../src/data/uploads")),
    ...(await import("../src/data/commands")),
    ...(await import("../src/data/drafts")),
    ...(await import("../src/data/outbox")),
  };
}
let server: Awaited<ReturnType<typeof loadClient>>;
let offline: boolean;
let epoch: string;
let changed: boolean;
let calls: Array<{ path: string; body: any }>;
let note: {
  id: string;
  title: string;
  markdown: string;
  folder_id: string;
  revision: string;
  created_at: string;
  updated_at: string;
  is_pinned: boolean;
  is_favorite: boolean;
};
let csrfFailure: boolean;
function storage() {
  const values = new Map<string, string>();
  return {
    getItem: (key: string) => values.get(key) || null,
    setItem: (key: string, value: string) => values.set(key, value),
    removeItem: (key: string) => values.delete(key),
  };
}
beforeEach(async () => {
  vi.resetModules();
  vi.stubGlobal("indexedDB", new IDBFactory());
  vi.stubGlobal("localStorage", storage());
  vi.stubGlobal("sessionStorage", storage());
  offline = false;
  csrfFailure = false;
  epoch = "epoch-a";
  changed = true;
  calls = [];
  note = {
    id: "note-a",
    title: "原文",
    markdown: "服务端正文",
    folder_id: "root-a",
    revision: "1",
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    is_pinned: false,
    is_favorite: false,
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string, options: RequestInit = {}) => {
      if (offline) throw new TypeError("offline");
      const url = new URL(input, "http://localhost");
      const path = url.pathname.replace("/api/v1", "");
      const body = options.body ? JSON.parse(String(options.body)) : undefined;
      calls.push({ path, body });
      if (path.endsWith("/content") && csrfFailure) {
        csrfFailure = false;
        return Response.json(
          { error: { code: "CSRF_FAILED" } },
          { status: 403 },
        );
      }
      let data: unknown;
      const proof = () => ({
        library_id: "lib",
        authorization_version: "1",
        library_epoch: epoch,
        content_hash: "h" + note.revision,
        edit_token: "t" + note.revision,
      });
      if (path.startsWith("/operations/")) data = { state: "unknown" };
      else if (path === "/bootstrap")
        data = {
          library_id: "lib",
          authorization_version: "1",
          library_epoch: epoch,
          csrf_token: "token",
          tree_revision: "1",
          sections: [
            { id: "section-a", code: "inbox", root_folder_id: "root-a" },
          ],
          capabilities: {
            management: true,
            note_recovery_v1: true,
            ai: true,
            feature_state: { version: "test-grant" },
          },
        };
      else if (
        path.endsWith("/children") ||
        path === "/tasks" ||
        path === "/tags"
      )
        data = { items: [] };
      else if (path === "/notes") data = { items: [note], next_cursor: null };
      else if (path === "/sync/note-bundles")
        data = { notes: [{ ...note, ...proof() }], versions: [], assets: [] };
      else if (path === "/settings")
        data = {
          version_limit: { value: 20, revision: "0" },
          attachment_max_bytes: { value: 5242880, revision: "0" },
        };
      else if (path === "/sync/entities")
        data = {
          items: [{ id: note.id, state: "active", revision: note.revision }],
        };
      else if (path === "/sync/changes") {
        data = {
          items: changed ? [{ entity_type: "note", entity_id: note.id }] : [],
          next_cursor: "cursor",
          window_token: "window",
          has_more: false,
        };
        changed = false;
      } else if (path.endsWith("/content")) {
        note = {
          ...note,
          title: body.title,
          markdown: body.markdown,
          revision: String(Number(note.revision) + 1),
        };
        changed = true;
        data = {
          ...proof(),
          id: note.id,
          revision: note.revision,
          writer_id: body.writer_id,
          accepted_client_seq: body.client_seq,
          operation_id: body.operation_id,
        };
      } else if (path.startsWith("/settings/") && options.method === "PUT")
        data = { revision: "1" };
      else throw Error("Unexpected request: " + path);
      return Response.json({ data });
    }),
  );
  server = await loadClient();
  openEditor = (await import("../src/data/edit-session")).openEditor;
  await server.loadServer();
});

it("requires a tombstone on every page before removing any missing body", async () => {
  const listing = await import("../src/data/listing");
  const { local, cachedBody } = await import("../src/data/note-cache");
  const db = await local, before = listing.state;
  const ids = [note.id, ...Array.from({ length: 100 }, (_, i) => "n" + i)];
  const pages: string[][] = [];
  const base = fetch;
  let complete = false;
  vi.stubGlobal("fetch", async (url: string, options: RequestInit) => {
    const { pathname, searchParams } = new URL(url, "http://localhost");
    if (pathname.endsWith("/sync/note-bundles"))
      return Response.json({ data: { notes: [], versions: [], assets: [] } });
    if (pathname.endsWith("/sync/entities")) {
      const page = searchParams.get("note_ids")!.split(",");
      pages.push(page);
      const items = page.map((id) => ({
        id, state: !complete && id === ids.at(-1) ? "active" : "deleted",
      }));
      return Response.json({ data: { items: items.reverse() } });
    }
    return base(url, options);
  });
  const cached = await db.get("state", "cache");
  await expect(server.refreshNotes([...ids, note.id])).rejects.toThrow(
    "部分正文尚未取回，稍后重新同步",
  );
  expect(pages).toEqual([ids.slice(0, 100), ids.slice(100)]);
  expect(listing.state).toBe(before);
  expect(await db.get("state", "cache")).toEqual(cached);
  expect((await cachedBody(epoch, note.id))?.note.body).toBe(note.markdown);

  complete = true;
  expect((await server.refreshNotes(ids)).notes).toEqual([]);
  expect((await db.get("state", "cache")).data.notes).toEqual([]);
  expect(await cachedBody(epoch, note.id)).toBeUndefined();
});

it("reads just the missing paste source and rejects mismatched asset information", async () => {
  const data = {
    id: "photo",
    owner_note_id: "original",
    original_name: "散步.png",
    mime: "image/png",
  };
  const read = vi.fn(async () => Response.json({ data }));
  vi.stubGlobal("fetch", read);
  expect(await server.readAssetInfo(data.id)).toEqual({
    noteId: "original",
    name: "散步.png",
    type: "image/png",
  });
  expect(read).toHaveBeenCalledWith("/api/v1/assets/photo", expect.anything());
  await expect(server.readAssetInfo("different")).rejects.toThrow("附件已变化");
});

it("overlaps tasks and settings but rejects a library switch before committing the snapshot", async () => {
  const original = fetch;
  let resume!: () => void;
  const pending = new Promise<void>((resolve) => (resume = resolve));
  vi.stubGlobal("fetch", async (url: string, options: RequestInit) => {
    if (url.includes("/tasks?")) await pending;
    return original(url, options);
  });
  calls.length = 0;
  const loading = server.loadServer();
  try {
    await vi.waitFor(() =>
      expect(calls.some(({ path }) => path === "/settings")).toBe(true),
    );
    epoch = "epoch-b";
  } finally {
    resume();
  }
  await expect(loading).rejects.toThrow("知识库已切换");
});

it("retains offline outbox and refreshes state after background synchronization", async () => {
  const opened = (await server.loadServer()).notes[0];
  offline = true;
  await expect(
    server.executeServer({
      type: "note.content",
      session: openEditor(opened),
      id: note.id,
      title: "草稿标题",
      body: "离线正文",
      manual: false,
    }),
  ).rejects.toThrow();
  expect(await server.pending()).toBe(1);
  offline = false;
  const result = await server.synchronize();
  expect(result.pending).toBe(0);
  expect(result.data?.notes[0].body).toBe("离线正文");
  expect(await server.draftGet(note.id)).toBeUndefined();
});

it("confirms an offline editor only for the last acknowledged save from this exact session", async () => {
  const { editorSyncState, persist } = await import("../src/data/edit-session");
  const opened = (await server.loadServer()).notes[0];
  const editor = openEditor(opened);
  const input = { title: "保存测试", body: "断线后继续编辑" };
  await persist(editor, input);
  offline = true;
  await expect(
    server.executeServer({
      type: "note.content",
      id: opened.id,
      session: editor,
      ...input,
      manual: false,
    }),
  ).rejects.toThrow();
  offline = false;
  const saved = (await server.synchronize()).data!.notes[0];
  expect(await editorSyncState(editor, input, saved)).toBe("confirmed");
  expect(await editorSyncState(openEditor(opened), input, saved)).toBe(
    "conflict",
  );
  expect(await editorSyncState(editor, input, opened)).toBe("conflict");
  expect(
    await editorSyncState(editor, { ...input, body: "新输入" }, saved),
  ).toBe("pending");
  await expect(
    editorSyncState({ ...editor, lastOperation: "other" }, input, saved),
  ).rejects.toThrow("匹配回执");
  await persist(editor, input);
  expect(await editorSyncState(editor, input, saved)).toBe("pending");
});

it("isolates old epoch writes without blocking current saves", async () => {
  const opened = (await server.loadServer()).notes[0];
  offline = true;
  await expect(
    server.executeServer({
      type: "note.content",
      session: openEditor(opened),
      id: note.id,
      title: "旧库草稿",
      body: "旧库正文",
      manual: false,
    }),
  ).rejects.toThrow();
  offline = false;
  epoch = "epoch-b";
  await server.loadServer();
  await server.executeServer({
    type: "note.content",
    session: openEditor((await server.loadServer()).notes[0]),
    id: note.id,
    title: "新库",
    body: "新库正文",
    manual: false,
  });
  expect(note.markdown).toBe("新库正文");
  const exported = await server.exportLocalDrafts();
  expect(exported.outbox).toHaveLength(1);
  expect(exported.outbox[0].blocked_reason).toContain("隔离");
  expect(
    calls
      .filter((c) => c.path.endsWith("/content"))
      .every((c) => c.body.library_epoch === "epoch-b"),
  ).toBe(true);
});

it("keeps restore preview and commit bound to the opened version and original proof", async () => {
  const original = (await server.loadServer()).notes[0];
  const requests: { method?: string; path: string; body: any }[] = [];
  const base = fetch;
  vi.stubGlobal("fetch", async (path: string, options: RequestInit) => {
    if (!path.startsWith("/api/v1/notes/note-a/restore"))
      return base(path, options);
    requests.push({
      method: options.method,
      path,
      body: JSON.parse(String(options.body)),
    });
    return Response.json({ data: { preview_token: "approved" } });
  });
  const preview = await server.previewRestore(original, "v1");
  const restore = {
    type: "history.restore",
    id: original.id,
    original,
    versionId: "v1",
  } as const;
  await expect(server.executeServer(restore)).rejects.toThrow("请先预览恢复");
  await server.executeServer({ ...restore, token: preview.preview_token });
  const proof = {
    library_id: "lib",
    library_epoch: epoch,
    authorization_version: "1",
    edit_token: "t1",
    current_revision: "1",
    version_id: "v1",
    operation_id: expect.any(String),
  };
  expect(requests).toEqual([
    { method: "POST", path: "/api/v1/notes/note-a/restore-preview", body: proof },
    {
      method: "POST",
      path: "/api/v1/notes/note-a/restore",
      body: { ...proof, preview_token: "approved" },
    },
  ]);
  expect(requests[0].body.operation_id).not.toBe(requests[1].body.operation_id);
  await server.draftPut(note.id, "未提交", "未保存的内容");
  for (const attempt of [
    () => server.previewRestore(original, "v1"),
    () => server.executeServer(restore),
  ])
    await expect(attempt()).rejects.toThrow("请先取出并处理本机草稿");
  expect(requests).toHaveLength(2);
});

it("discovers another writer draft with its identity and requires explicit recovery", async () => {
  await server.draftPut(note.id, "遗留草稿", "新标签页仍可取出");
  vi.resetModules();
  sessionStorage.removeItem("gulunote-writer");
  server = await loadClient();
  openEditor = (await import("../src/data/edit-session")).openEditor;
  await server.connect();
  const draft = await server.draftGet(note.id);
  expect(draft.recovered).toBe(true);
  expect(draft.body).toBe("新标签页仍可取出");
  expect((await server.listDrafts())[0]).toMatchObject({
    epoch: "epoch-a",
    noteId: note.id,
    title: "遗留草稿",
  });
});

it.each(["library", "epoch", "authorization", "management", "token"])(
  "retries a rejected provider write only with unchanged access after a change of %s",
  async (field) => {
    const fetch = globalThis.fetch;
    const attempts: string[] = [];
    vi.stubGlobal("fetch", async (url: string, options: RequestInit) => {
      if (url.endsWith("/bootstrap")) {
        const { data } = await (await fetch(url, options)).json();
        data.csrf_token = "renewed";
        if (field === "library") data.library_id = "other";
        if (field === "epoch") data.library_epoch = "other";
        if (field === "authorization") data.authorization_version = "2";
        if (field === "management") data.capabilities.management = false;
        return Response.json({ data });
      }
      attempts.push(String(options.body));
      return attempts.length === 1
        ? Response.json({ error: { code: "CSRF_FAILED" } }, { status: 403 })
        : Response.json({ data: { ok: true } });
    });
    const result = server.write("/providers/same/credentials", { action: "clear" });
    if (field === "token") {
      await expect(result).resolves.toEqual({ ok: true });
      expect(attempts).toEqual([attempts[0], attempts[0]]);
    } else {
      await expect(result).rejects.toThrow("权限已变化");
      expect(attempts).toHaveLength(1);
    }
  },
);

it("does not test a provider after bootstrap changes the library with the same feature version", async () => {
  const fetch = globalThis.fetch;
  const sent: string[] = [];
  vi.stubGlobal("fetch", async (url: string, options: RequestInit) => {
    if (url.endsWith("/bootstrap")) {
      const { data } = await (await fetch(url, options)).json();
      return Response.json({ data: { ...data, library_id: "other" } });
    }
    sent.push(url);
    return Response.json({ data: {} });
  });
  await expect(server.write("/providers/same/test")).rejects.toThrow("权限已变化");
  expect(sent).toEqual([]);
});

it("refreshes an expired CSRF session while preserving the immutable operation", async () => {
  csrfFailure = true;
  await server.executeServer({
    type: "note.content",
    session: openEditor((await server.loadServer()).notes[0]),
    id: note.id,
    title: "标题",
    body: "正文",
    manual: true,
  });
  const attempts = calls.filter((c) => c.path.endsWith("/content"));
  expect(attempts).toHaveLength(2);
  expect(attempts[0].body).toEqual(attempts[1].body);
  expect(await server.pending()).toBe(0);
});

it("does not reload complete bundles when the synchronization cursor is unchanged", async () => {
  await server.synchronize();
  calls = [];
  expect((await server.synchronize()).data?.notes[0].id).toBe(note.id);
  expect(calls.some((c) => c.path === "/sync/note-bundles")).toBe(false);
});

it("persists browser reading settings through a server refresh", async () => {
  const data = await server.loadServer();
  await server.executeServer({
    type: "preferences",
    preferences: { ...data.preferences, fontSize: 19, readingWidth: 820 },
  });
  expect((await server.loadServer()).preferences).toMatchObject({
    fontSize: 19,
    readingWidth: 820,
  });
});

it("rejects a success response without the API envelope", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => Response.json({ unexpected: true })),
  );
  await expect(server.api("/broken")).rejects.toThrow("无效响应");
});

it("keeps a live editor's old epoch after a background reconnect and restore", async () => {
  const opened = (await server.loadServer()).notes[0];
  epoch = "epoch-b";
  await server.synchronize();
  expect(openEditor(opened).epoch).toBe("epoch-a");
  await server.draftPut(
    note.id,
    "恢复前草稿",
    "不能写入新库",
    opened.libraryEpoch,
  );
  calls = [];
  await expect(
    server.executeServer({
      type: "note.content",
      session: openEditor(opened),
      id: note.id,
      title: "恢复前草稿",
      body: "不能写入新库",
      manual: true,
    }),
  ).rejects.toThrow("隔离");
  expect(note.markdown).toBe("服务端正文");
  expect(calls.some((c) => c.path.endsWith("/content"))).toBe(false);
  expect((await server.listDrafts())[0]).toMatchObject({
    epoch: "epoch-a",
    body: "不能写入新库",
  });
  expect(await server.draftGet(note.id, "epoch-b")).toBeUndefined();
});

it("assigns separate writers even when a duplicated tab inherits sessionStorage", async () => {
  sessionStorage.setItem("gulunote-writer", "copied-writer");
  await server.draftPut(note.id, "第一页", "第一份未提交草稿");
  vi.resetModules();
  const second = await loadClient();
  await second.loadServer();
  await second.draftPut(note.id, "第二页", "第二份未提交草稿");
  const drafts = await second.listDrafts();
  expect(drafts).toHaveLength(2);
  expect(new Set(drafts.map((d) => d.key)).size).toBe(2);
  expect((await server.draftGet(note.id)).body).toBe("第一份未提交草稿");
  expect((await second.draftGet(note.id)).body).toBe("第二份未提交草稿");
});

it.each(["pin", "unpin"] as const)("rolls back both offline keys if %s fails between writes", async (action) => {
  const { local, updateOfflinePin } = await import("../src/data/note-cache");
  const db = await local;
  const pin = { section: "inbox", folderId: "atomic" };
  if (action === "unpin") await updateOfflinePin(pin, "pin");
  const snapshot = () => Promise.all([db.getAllKeys("state"), db.getAll("state")]);
  const before = await snapshot();
  const put = IDBObjectStore.prototype.put;
  const failure = vi.spyOn(IDBObjectStore.prototype, "put").mockImplementation(
    function (this: IDBObjectStore, value, key) {
      if (key !== "offline_pins" || action === "unpin") throw Error("write failed");
      return put.call(this, value, key);
    },
  );
  try {
    await expect(updateOfflinePin(pin, action)).rejects.toThrow("write failed");
    expect(await snapshot()).toEqual(before);
  } finally {
    failure.mockRestore();
  }
});

it("merges simultaneous unpins from independent windows", async () => {
  const { local } = await import("../src/data/note-cache");
  const pins = ["one", "two", "keep"].map((folderId) => ({ section: "inbox", folderId }));
  await (await local).put("state", pins, "offline_pins");
  vi.resetModules();
  const peer = await import("../src/data/server");
  await peer.offlinePins();
  await Promise.all([
    server.unpinOfflineFolder("inbox", "one"),
    peer.unpinOfflineFolder("inbox", "two"),
  ]);
  expect(await server.offlinePins()).toEqual(pins.slice(2));
});

it.each(["different", "same", "repin", "already pinned", "both failed"])(
  "isolates a late offline pin failure from another window (%s)",
  async (mode) => {
    const db = await (await import("../src/data/note-cache")).local;
    const existing = { section: "inbox", folderId: "keep" };
    const target = { section: "inbox", folderId: null };
    await db.put("state", mode === "already pinned" ? [existing, target] : [existing], "offline_pins");
    vi.resetModules();
    const peer = await import("../src/data/server");
    const original = fetch;
    let began!: () => void, release!: () => void;
    const waiting = new Promise<void>((resolve) => (began = resolve));
    const held = new Promise<void>((resolve) => (release = resolve));
    let blocked = false;
    vi.stubGlobal("fetch", async (url: string, options: RequestInit) => {
      if (new URL(url, "http://localhost").pathname === "/api/v1/tags") {
        if (!blocked) {
          blocked = true;
          began();
          await held;
          throw Error("first failure");
        }
        if (mode === "both failed") throw Error("second failure");
      }
      return original(url, options);
    });
    const first = server.pinOfflineFolder("inbox", null);
    await waiting;
    const wanted = mode === "different" ? "other" : null;
    if (mode === "already pinned" || mode === "repin") await peer.unpinOfflineFolder("inbox", null);
    if (mode === "different") await peer.unpinOfflineFolder("inbox", "keep");
    if (mode === "both failed")
      await expect(peer.pinOfflineFolder("inbox", null)).rejects.toThrow("second failure");
    else if (mode !== "already pinned") await peer.pinOfflineFolder("inbox", wanted);
    release();
    await expect(first).rejects.toThrow("first failure");
    const expected = mode === "different" ? [{ ...existing, folderId: wanted }]
      : mode === "both failed" || mode === "already pinned" ? [existing] : [existing, target];
    expect(await server.offlinePins()).toEqual(expected);
    expect(await db.get("state", "offline_pins")).toEqual(expected);
    expect((await db.getAllKeys("state")).filter((key) => String(key).startsWith("pin_claim:"))).toEqual([]);
  },
);

it("旧服务的完整缓存仍可离线打开，断网时不能谎报已固定整个目录", async () => {
  await server.loadServer();
  offline = true;
  await expect(server.pinOfflineFolder("inbox", null)).rejects.toThrow(
    "需要先连接",
  );
  expect(await server.offlinePins()).toEqual([]);
  await server.loadServer();
  const result = await server.ensureServerNote("note-a");
  expect(result.notes[0].body).toBe("服务端正文");
  expect(result.notes[0].bodyLoaded).toBe(true);
});

it.each(["library", "epoch", "authorization", "management", "feature", "token"])(
  "binds the question before provider lookup across a change of %s",
  async (field) => {
    const fetch = globalThis.fetch;
    const sent: string[] = [];
    vi.stubGlobal("fetch", async (url: string, options?: RequestInit) => {
      if (url.endsWith("/bootstrap")) {
        const { data } = await (await fetch(url, options)).json();
        if (field === "library") data.library_id = "other";
        if (field === "epoch") data.library_epoch = "restored";
        if (field === "authorization") data.authorization_version = "2";
        if (field === "management") data.capabilities.management = false;
        if (field === "feature") data.capabilities.feature_state.version = "other";
        data.csrf_token = "renewed";
        return Response.json({ data });
      }
      if (url.endsWith("/providers")) {
        await server.connect();
        return Response.json({ data: { items: [{ id: "same", revision: "1" }] } });
      }
      sent.push(url.split("/ai/")[1]);
      if (url.endsWith("/scope-preview"))
        return Response.json({ data: { confirmation: "proof", expires: 123, previews: [{}] } });
      if (url.endsWith("/questions"))
        return Response.json({ data: { request_id: "r", session_id: "s", state: "queued" } });
      return Response.json({ data: { id: "r", state: "completed", result_json: { answer: "done" } } });
    });
    const result = server.askServer(
      "original", "all", new AbortController().signal, undefined, false, undefined,
      { providerId: "same", providerRevision: "1" },
    );
    if (field === "token") {
      await expect(result).resolves.toMatchObject({ text: "done" });
      expect(sent).toEqual(["scope-preview", "questions", "requests/r"]);
    } else {
      const response = await result.catch((e) => e);
      expect(sent).toEqual([]);
      expect(response).toBeInstanceOf(Error);
    }
  },
);

it.each(["response", "stop"])(
  "does not apply a late AI %s to a restored library",
  async (action) => {
    const fetch = globalThis.fetch;
    const controller = new AbortController();
    const progress = vi.fn(), cancelled = vi.fn();
    vi.stubGlobal("fetch", async (url: string, options?: RequestInit) => {
      if (url.endsWith("/ai/requests/r")) {
        epoch = "restored";
        await server.connect();
        if (action === "stop") {
          controller.abort();
          throw new DOMException("stop", "AbortError");
        }
        return Response.json({ data: { id: "r", state: "completed" } });
      }
      if (url.endsWith("/cancel")) {
        cancelled(JSON.parse(String(options?.body)).library_epoch);
        return Response.json({ data: {} });
      }
      return fetch(url, options);
    });
    const result = await server.waitAI("r", controller.signal, progress).catch((e) => e);
    expect(progress).not.toHaveBeenCalled();
    expect(cancelled).not.toHaveBeenCalled();
    expect(result).toBeInstanceOf(Error);
  },
);

it("keeps a late receipt out of the new authorization's transcript", async () => {
  const fetch = globalThis.fetch;
  const progress = vi.fn(), read = vi.fn();
  let changed = false;
  vi.stubGlobal("fetch", async (url: string, options?: RequestInit) => {
    if (url.endsWith("/providers"))
      return Response.json({ data: { items: [{ id: "same", revision: "1" }] } });
    if (url.endsWith("/ai/scope-preview"))
      return Response.json({ data: { confirmation: "proof", expires: 123, previews: [{}] } });
    if (url.endsWith("/ai/questions")) {
      changed = true;
      await server.connect();
      return Response.json({ data: { request_id: "r", session_id: "s", state: "queued" } });
    }
    if (url.endsWith("/ai/requests/r")) {
      read();
      return Response.json({ data: { id: "r", state: "completed", result_json: { answer: "old" } } });
    }
    if (changed && url.endsWith("/bootstrap")) {
      const { data } = await (await fetch(url, options)).json();
      return Response.json({ data: { ...data, authorization_version: "2" } });
    }
    return fetch(url, options);
  });
  const result = await server.askServer(
    "original", "all", new AbortController().signal, progress, false, undefined,
    { providerId: "same" },
  ).catch((e) => e);
  expect(progress).not.toHaveBeenCalled();
  expect(read).not.toHaveBeenCalled();
  expect(result).toBeInstanceOf(Error);
});

it("sends with the visible account even if another tab changes the global selection", async () => {
  const baseFetch = globalThis.fetch;
  vi.stubGlobal("window", { confirm: () => true });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, options?: RequestInit) => {
      if (url.endsWith("/ai/scope-preview")) {
        expect(JSON.parse(String(options?.body))).toMatchObject({
          provider_id: "visible",
          expected_provider_revision: "3",
        });
        return Response.json({
          data: { confirmation: "proof", expires: 123, previews: [{}] },
        });
      }
      if (url.endsWith("/providers"))
        return Response.json({
          data: { items: [{ id: "visible", revision: "3" }] },
        });
      if (url.endsWith("/ai/questions")) {
        const body = JSON.parse(String(options?.body));
        expect(body.provider_id).toBe("visible");
        expect(new Headers(options?.headers).get("X-Feature-Version")).toBe(
          "test-grant",
        );
        return Response.json({
          data: { request_id: "request", session_id: "session" },
        });
      }
      if (url.endsWith("/ai/requests/request"))
        return Response.json({
          data: {
            id: "request",
            session_id: "session",
            state: "completed",
            evidence: [],
            result_json: { answer: "独立账号回答", citations: [] },
          },
        });
      return baseFetch(url, options);
    }),
  );
  localStorage.setItem("gulunote.provider", "other-tab-account");
  const answer = await server.askServer(
    "问题",
    "all",
    new AbortController().signal,
    undefined,
    false,
    undefined,
    { providerId: "visible", providerRevision: "3" },
  );
  expect(answer.text).toBe("独立账号回答");
  await expect(
    server.askServer(
      "问题",
      "all",
      new AbortController().signal,
      undefined,
      false,
      undefined,
      { providerId: "visible", providerRevision: "2" },
    ),
  ).rejects.toThrow("配置已变化");
});

it("首次轮询前停止回答也能绑定已受理的会话，并只取消一次", async () => {
  const baseFetch = globalThis.fetch;
  const controller = new AbortController();
  const calls: string[] = [];
  const confirm = vi.fn();
  vi.stubGlobal("window", { confirm });
  vi.stubGlobal("fetch", async (url: string, options?: RequestInit) => {
    if (url.endsWith("/providers"))
      return Response.json({ data: { items: [{ id: "one", revision: "1" }] } });
    if (url.endsWith("/ai/scope-preview"))
      return Response.json({
        data: { confirmation: "proof", expires: 123, previews: [{}] },
      });
    if (url.endsWith("/ai/questions")) {
      controller.abort();
      return Response.json({
        data: { request_id: "r", session_id: "s", state: "queued" },
      });
    }
    if (url.includes("/ai/requests/")) {
      calls.push(url.split("/ai/requests/")[1]);
      return Response.json({ data: { state: "cancelled" } });
    }
    return baseFetch(url, options);
  });
  const progress = vi.fn();
  await expect(
    server.askServer("问题", "all", controller.signal, progress, false, undefined, {
      providerId: "one",
    }),
  ).rejects.toMatchObject({ name: "AbortError" });
  expect(progress).toHaveBeenCalledWith({ id: "r", session_id: "s", state: "queued" });
  expect(calls).toEqual(["r/cancel"]);
  expect(confirm).not.toHaveBeenCalled();
});

it.each(["review", "abort"])("提交前%s保留范围校验，不发送任何模型请求", async (choice) => {
  const baseFetch = globalThis.fetch;
  const controller = new AbortController();
  const confirm = vi.fn(() => false);
  const submitted = vi.fn();
  vi.stubGlobal("window", { confirm });
  vi.stubGlobal("fetch", async (url: string, options?: RequestInit) => {
    if (url.endsWith("/providers"))
      return Response.json({ data: { items: [{ id: "one", revision: "1" }] } });
    if (url.endsWith("/ai/scope-preview")) {
      if (choice === "abort") controller.abort();
      return Response.json({
        data: { confirmation: "proof", expires: 123, previews: [{}] },
      });
    }
    if (url.endsWith("/ai/questions")) submitted();
    return baseFetch(url, options);
  });
  const request = server.askServer("范围", "all", controller.signal, undefined, false, undefined, {
    providerId: "one", reviewBeforeSend: choice === "review",
  });
  await expect(request).rejects.toMatchObject({
    name: choice === "review" ? "PreviewCancelled" : "AbortError",
  });
  expect(confirm).toHaveBeenCalledTimes(choice === "review" ? 1 : 0);
  expect(submitted).not.toHaveBeenCalled();
});

it("reports network interruption without leaking the browser's raw fetch error", async () => {
  offline = true;
  await expect(server.api("/notes")).rejects.toMatchObject({
    code: "NETWORK_UNAVAILABLE",
    retryable: true,
  });
  await expect(server.api("/notes")).rejects.toThrow("暂时无法连接服务器");
});

it("distinguishes request timeout from deliberate cancellation", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn().mockRejectedValue(new DOMException("deadline", "TimeoutError")),
  );
  await expect(server.api("/notes")).rejects.toMatchObject({
    code: "REQUEST_TIMEOUT",
  });
  const cancel = new AbortController();
  cancel.abort();
  const aborted = new DOMException("cancelled", "AbortError");
  vi.stubGlobal("fetch", vi.fn().mockRejectedValue(aborted));
  await expect(server.api("/notes", { signal: cancel.signal })).rejects.toBe(
    aborted,
  );
});

it("shares simultaneous session initialization", async () => {
  calls = [];
  await Promise.all([server.connect(), server.connect(), server.connect()]);
  expect(calls.filter((c) => c.path === "/bootstrap")).toHaveLength(1);
});

it.each(["connect", "loadServer", "synchronize", "flush"] as const)(
  "shares the same %s promise only for overlapping calls",
  async (method) => {
    const start = server[method];
    if (method !== "flush") {
      offline = true;
      const disconnected = start();
      expect(start()).toBe(disconnected);
      if (method === "loadServer") {
        await expect(disconnected).resolves.toMatchObject({ notes: [{ id: note.id }] });
        expect(server.connection.online).toBe(false);
      } else await expect(disconnected).rejects.toThrow();
      offline = false;
    }
    const first = start();
    expect(start()).toBe(first);
    await first;
    const next = start();
    expect(next).not.toBe(first);
    await next;
  },
);

it("recovers a newly loaded page even with a saved unchanged sync cursor", async () => {
  await server.synchronize();
  changed = false;
  vi.resetModules();
  server = await loadClient();
  openEditor = (await import("../src/data/edit-session")).openEditor;
  const recovered = await server.synchronize();
  expect(recovered.data?.notes[0].id).toBe(note.id);
  expect(recovered.pending).toBe(0);
});

it("keeps the compatible cache when a request fails after successful bootstrap", async () => {
  const original = globalThis.fetch;
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string, options?: RequestInit) => {
      if (url.includes("/tasks"))
        return Promise.reject(new TypeError("Failed to fetch"));
      return original(url, options);
    }),
  );
  const cached = await server.loadServer();
  expect(cached.notes[0].id).toBe(note.id);
  expect(server.connection.notice).toContain("浏览器缓存");
  vi.stubGlobal("fetch", original);
  const recovered = await server.synchronize();
  expect(recovered.data?.notes[0].id).toBe(note.id);
  expect(recovered.message).toBe("");
});

it.each(["epoch", "library", "settings", "partial", "after-partial"])(
  "keeps offline data separate from a replaced bootstrap (%s)",
  async (phase) => {
    const db = await (await import("../src/data/note-cache")).local;
    const saved = await db.get("state", "bootstrap");
    const cache = await db.get("state", "cache");
    expect(cache.data.taskScope.library_id).toBe(saved.library_id);
    const other = phase === "epoch" || phase === "after-partial"
      ? { ...saved, library_epoch: "replacement" }
      : { ...saved, library_id: "another" };
    if (phase === "settings") {
      delete cache.data.taskScope;
      await db.put("state", cache, "cache");
    }
    if (phase.endsWith("partial")) {
      const original = globalThis.fetch;
      vi.stubGlobal("fetch", vi.fn((url: string, options?: RequestInit) => {
        if (url.endsWith("/bootstrap")) return Promise.resolve(Response.json({ data: other }));
        if (url.includes("/tasks")) return Promise.reject(new TypeError("offline"));
        return original(url, options);
      }));
      await expect(server.loadServer()).rejects.toMatchObject({ code: "NETWORK_UNAVAILABLE" });
      expect(await db.get("state", "bootstrap")).toEqual(other);
    } else await db.put("state", other, "bootstrap");
    vi.resetModules();
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("offline")));
    const fresh = await import("../src/data/server");
    await expect(fresh.loadServer()).rejects.toMatchObject({ code: "NETWORK_UNAVAILABLE" });
    expect(await db.get("state", "cache")).toEqual(cache);
    await db.put("state", saved, "bootstrap");
    expect((await fresh.loadServer()).notes[0].id).toBe(note.id);
  },
);

it("can reopen older compatible offline data without task or settings scope", async () => {
  const db = await (await import("../src/data/note-cache")).local;
  const cache = await db.get("state", "cache");
  delete cache.data.taskScope;
  delete cache.data.preferences.settingsScope;
  await db.put("state", cache, "cache");
  offline = true;
  vi.resetModules();
  const fresh = await import("../src/data/server");
  expect((await fresh.loadServer()).notes[0].id).toBe(note.id);
});

it.each([
  ["library_id", undefined],
  ["library_id", null],
  ["library_epoch", undefined],
  ["library_epoch", null],
  ["library_id", "demo"],
  ["library_id", ""],
  ["library_epoch", "  "],
  ["library_id", ["lib"]],
  ["library_epoch", "first.second"],
  ["authorization_version", 1],
  ["authorization_version", ""],
])("keeps drafts editable when bootstrap has invalid %s (%j)", async (field, value) => {
  const { draft, freeze, saveDraft } = await import("../src/data/capture-store");
  const input = { markdown: "保留草稿", files: [] };
  const key = server.libraryScope() + ".quick";
  await saveDraft(key, input, { markdown: "", files: [] });
  const original = globalThis.fetch;
  const saved = await (await original("/api/v1/bootstrap")).json();
  vi.stubGlobal("fetch", async () =>
    Response.json({ data: { ...saved.data, [field as string]: value } }),
  );
  await server.connect();
  expect(() => freeze(input, "UTC", true)).toThrow("请先连接笔记库");
  expect(await draft(key)).toEqual(input);
  vi.stubGlobal("fetch", original);
  await server.connect();
  expect(freeze(input, "UTC", true).origin).toEqual({
    library_id: "lib", library_epoch: epoch, authorization_version: "1",
  });
});

it("does not reuse another epoch's cache after a partial reconnect failure", async () => {
  epoch = "restored-library";
  const original = globalThis.fetch;
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string, options?: RequestInit) => {
      if (url.includes("/tasks"))
        return Promise.reject(new TypeError("Failed to fetch"));
      return original(url, options);
    }),
  );
  await expect(server.loadServer()).rejects.toMatchObject({
    code: "NETWORK_UNAVAILABLE",
  });
});

it("recognizes a transport failure while receiving a response body", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue({
      ok: true,
      json: () => Promise.reject(new TypeError("Failed to fetch")),
    }),
  );
  await expect(server.api("/notes")).rejects.toMatchObject({
    code: "NETWORK_UNAVAILABLE",
  });
});

it("does not classify malformed JSON as a disconnected server", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue({
      ok: true,
      json: () => Promise.reject(new SyntaxError("invalid JSON")),
    }),
  );
  await expect(server.api("/notes")).rejects.toThrow("服务返回了无效响应");
});

function mockTasks() {
  const original = globalThis.fetch;
  const scope = { library_epoch: epoch, library_id: "lib" };
  const row = {
    ...scope,
    id: "T",
    title: "T",
    revision: "7",
    description: "",
    plan_kind: "day",
    plan_start: new Date().toLocaleDateString("sv-SE", {
      timeZone: "Asia/Shanghai",
    }),
    due_date: null,
    note_ids: ["A", "B", "C"],
    note_links: ["A", "B", "C"].map((note_id) => ({
      note_id,
      is_broken: note_id === "B",
      reason: note_id === "B" ? "trashed" : null,
    })),
    edit_token: "original",
  };
  const writes: Array<{ method: string; url: string; body: any }> = [];
  let lost = false,
    unknown = false;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, options: RequestInit = {}) => {
      if (url.endsWith("/bootstrap"))
        return Response.json({
          data: {
            ...scope,
            library_epoch: epoch,
            csrf_token: "token",
            tree_revision: "1",
            sections: [
              { id: "section-a", code: "inbox", root_folder_id: "root-a" },
            ],
            capabilities: { edit_token_v1: true },
          },
        });
      if (url.includes("/tasks?"))
        return Response.json({ data: { items: [row], total: 1 } });
      const done = {
        ...row,
        revision: "8",
        completed_at: "2026-12-16T00:00:00Z",
        edit_token: "confirmed",
      };
      if (url.includes("/operations/"))
        return Response.json({
          data: unknown
            ? { state: "unknown" }
            : { state: "committed", result: done },
        });
      if (url.includes("/tasks/T")) {
        const body = JSON.parse(String(options.body));
        writes.push({ method: options.method!, url, body });
        if (lost) throw new TypeError("offline");
        return Response.json({
          data:
            body.completed === false
              ? { ...row, revision: "9", completed_at: null }
              : done,
        });
      }
      return original(url, options);
    }),
  );
  return {
    writes,
    scope,
    lose: (value: boolean, missing = false) => {
      lost = value;
      unknown = missing;
    },
  };
}

it.each(["Home", "Planner"])(
  "%s completion sends only the original row command and resolves a lost reply",
  async (page) => {
    const { writes, scope, lose } = mockTasks();
    const data = await server.loadServer();
    const task = data.tasks[0];
    expect(task.links?.map((e) => e.note_id)).toEqual(["A", "B", "C"]);
    expect(task.links?.[1].is_broken).toBe(true);
    const React = await import("react");
    const { renderToStaticMarkup } = await import("react-dom/server");
    const { MemoryRouter } = await import("react-router-dom");
    let action: ReturnType<typeof server.executeServer> | undefined;
    vi.doMock("../src/data/context", () => ({
      useLibrary: () => ({
        data,
        // SSR 没有 effect，取本地已读原行。写入仍走真实服务及回执路径。
        mode: "demo",
        runTask: (cmd: import("../src/data/commands").Command) => {
          action = server.executeServer(cmd);
          return action;
        },
      }),
    }));
    const Page =
      page === "Home"
        ? (await import("../src/pages/Home")).Home
        : (await import("../src/pages/Planner")).Planner;
    const { Actions } = await import("../src/components/Actions");
    const buttons: Array<() => void> = [];
    function find(node: React.ReactNode) {
      React.Children.forEach(node, (child) => {
        if (
          !React.isValidElement<{
            children: React.ReactNode;
            className: string;
            onClick: () => void;
          }>(child)
        )
          return;
        if (child.type === Actions)
          find(Actions(child.props as React.ComponentProps<typeof Actions>));
        if (child.type === "button" && child.props.className === "check")
          buttons.push(child.props.onClick);
        find(child.props.children);
      });
    }
    const { HomeContent } = await import("../src/pages/Home");
    function Capture() {
      const root = Page();
      if (page === "Home") {
        // Home now delegates task commands to its dashboard child.
        const content = root.type === HomeContent ? root : React.Children.toArray(root.props.children).find(
          (c) => React.isValidElement(c) && c.type === HomeContent,
        );
        if (!React.isValidElement<React.ComponentProps<typeof HomeContent>>(content))
          throw Error("Missing Home dashboard");
        find(HomeContent(content.props));
      } else find(root);
      return null;
    }
    try {
      renderToStaticMarkup(
        React.createElement(MemoryRouter, null, React.createElement(Capture)),
      );
    } finally {
      vi.doUnmock("../src/data/context");
    }
    expect(buttons).toHaveLength(1);
    lose(true);
    buttons[0]();
    const done = (await action!)!.tasks[0];
    expect(writes).toEqual([
      {
        method: "PUT",
        url: "/api/v1/tasks/T/completion",
        body: {
          ...scope,
          operation_id: expect.any(String),
          expected_revision: "7",
          edit_token: "original",
          completed: true,
        },
      },
    ]);
    expect(done.completedAt).toBe("2026-12-16T00:00:00Z");
    lose(false);
    const reopened = (
      await server.executeServer({
        type: "task.complete",
        task: done,
        completed: false,
      })
    ).tasks[0];
    expect(writes[1].body).toMatchObject({
      edit_token: "confirmed",
      expected_revision: "8",
      completed: false,
    });
    expect(reopened.done).toBe(false);
  },
);

it("retries identical unknown writes with the same id, never an entire task", async () => {
  const { writes, lose } = mockTasks();
  const task = (await server.loadServer()).tasks[0];
  const cmd = {
    type: "task.patch" as const,
    task,
    fields: { title: "new" },
    remove: ["B"],
  };
  lose(true, true);
  await expect(server.executeServer(cmd)).rejects.toThrow("结果未确认");
  lose(false, true);
  await server.executeServer(cmd);
  expect(writes[0]).toEqual(writes[1]);
  expect(writes[0].method).toBe("PATCH");
  expect(writes[0].body.fields).toEqual({ title: "new" });
  expect(writes[0].body.remove_note_ids).toEqual(["B"]);
  expect(writes[0].body).not.toHaveProperty("note_ids");
});

it("never borrows a fresh credential or epoch for old intent", async () => {
  const { writes } = mockTasks();
  const task = (await server.loadServer()).tasks[0];
  await expect(
    server.executeServer({
      type: "task.complete",
      task: { ...task, editToken: undefined },
      completed: true,
    }),
  ).rejects.toThrow();
  epoch = "other";
  await server.connect();
  await expect(
    server.executeServer({
      type: "task.patch",
      task,
      fields: { period: "day", date: "2026-12-16" },
    }),
  ).rejects.toThrow();
  expect(writes).toHaveLength(0);
});

it("does not accept an old receipt over a later revision", async () => {
  const { taskPatch } = await import("../src/data/tasks");
  const { scope } = mockTasks();
  const data = await server.loadServer();
  const old = { ...scope, id: "T", revision: "6", note_ids: [] };
  expect(() => taskPatch([old], "receipt")(data)).toThrow("更新版本");
});

it("keeps T1's receipt but reloads N after T2 and ignores an old continuation", async () => {
  const { taskPatch, submitTask, reverseTaskQuery } = await import(
    "../src/data/tasks"
  );
  const { scope } = mockTasks();
  const data = await server.loadServer();
  const first = {
    ...scope,
    id: "T1",
    revision: "8",
    note_ids: ["N"],
    note_task_counts: { N: 1 },
  };
  const second = { ...first, id: "T2", note_task_counts: { N: 2 } };
  const api = vi
    .fn()
    .mockRejectedValueOnce(Error("lost reply"))
    .mockResolvedValueOnce({ state: "unknown" })
    .mockResolvedValueOnce({ state: "committed", result: first });
  const command = {
    type: "task.patch" as const,
    task: { ...data.tasks[0], id: "T1" },
    add: ["N"],
  };
  await expect(submitTask(command, api)).rejects.toThrow("结果未确认");
  const afterT2 = taskPatch([second], "receipt")(data);
  const saved = await submitTask(command, api);
  expect(saved.note_task_counts.N).toBe(1);
  expect(api).toHaveBeenCalledTimes(3);
  expect(taskPatch([saved], "receipt")(afterT2).taskCounts).toBeUndefined();

  const accept = vi.fn(),
    fail = vi.fn();
  let release!: (page: object) => void;
  const read = vi
    .fn()
    .mockResolvedValueOnce({
      items: [first],
      total: 101,
      next_cursor: "old",
      list_revision: "1",
    })
    .mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          release = resolve;
        }),
    )
    .mockResolvedValueOnce({
      items: [first, second],
      total: 2,
      list_revision: "2",
    });
  const old = reverseTaskQuery(read, "N", scope, accept, fail);
  await old.load();
  const late = old.load();
  old.close();
  await reverseTaskQuery(read, "N", scope, accept, fail).load();
  release({ items: [first], total: 1, list_revision: "1" });
  await late;
  expect(accept).toHaveBeenCalledTimes(2);
  expect(accept.mock.lastCall?.[1]).toBe(2);
  expect(fail).not.toHaveBeenCalled();
});

it("keeps the replayed T1 receipt out of N after another client unlinks it", async () => {
  const { taskPatch, noteTaskRows, reverseTaskQuery, submitTask } =
    await import("../src/data/tasks");
  const { scope } = mockTasks();
  const data = await server.loadServer();
  const row = {
    ...scope,
    id: "T1",
    revision: "2",
    title: "first",
    note_ids: ["N"],
    note_links: [{ note_id: "N", is_broken: false, reason: null }],
    note_task_counts: { N: 1 },
    edit_token: "first-2",
  };
  const other = {
    ...row,
    id: "T2",
    title: "second",
    edit_token: "second-2",
    note_task_counts: { N: 2 },
  };
  const command = {
    type: "task.patch" as const,
    task: { ...data.tasks[0], id: "T1", revision: "1" },
    add: ["N"],
  };
  const api = vi
    .fn()
    .mockRejectedValueOnce(Error("lost reply"))
    .mockResolvedValueOnce({ state: "unknown" })
    .mockResolvedValueOnce({ state: "committed", result: row });
  await expect(submitTask(command, api)).rejects.toThrow("结果未确认");
  const saved = await submitTask(command, api);
  const op = JSON.parse(api.mock.calls[0][1].body).operation_id;
  expect(api.mock.calls[2][0]).toBe(api.mock.calls[1][0]);
  expect(api.mock.calls[2][0]).toContain("/operations/" + op);
  const updated = taskPatch([other], "receipt")(data);
  const cache = taskPatch([saved], "receipt")(updated).tasks;
  const accept = vi.fn();
  const read = vi
    .fn()
    .mockResolvedValueOnce({ items: [other], total: 1, list_revision: "5" })
    .mockResolvedValueOnce({ items: [], total: 0, list_revision: "6" });
  for (const expected of [["T2"], []]) {
    const request = reverseTaskQuery(read, "N", scope, accept, vi.fn());
    await request.load();
    request.close();
    const [reverse, count] = accept.mock.lastCall!;
    const { rows, members, conflicts, available } = noteTaskRows(
      "N",
      reverse,
      cache,
      count === reverse.length,
    );
    expect(conflicts.has("T1")).toBe(true);
    expect(available(rows.get("T1")!)).toBe(false);
    expect(available(rows.get("T2")!)).toBe(expected.length === 1);
    expect(members.map((t) => t.id)).toEqual(expected);
    expect(count).toBe(expected.length);
    expect(rows.get("T1")?.revision).toBe("2");
  }
  expect(saved).toEqual(row);
  expect(saved.note_task_counts.N).toBe(1);
});

it("keeps each reverse page authoritative during unlink and concurrent refresh", async () => {
  const { noteTaskRows, readTask, reverseTaskQuery } = await import(
    "../src/data/tasks"
  );
  const { scope } = mockTasks();
  const raw = Array.from({ length: 101 }, (_, i) => ({
    ...scope,
    id: "T" + i,
    title: "task" + i,
    revision: "2",
    edit_token: "proof" + i,
    note_ids: ["N"],
    note_links: [{ note_id: "N", is_broken: false, reason: null }],
  }));
  const cache = raw.map(readTask);
  const accept = vi.fn(),
    fail = vi.fn();
  const read = vi
    .fn()
    .mockResolvedValueOnce({
      items: raw.slice(0, 100),
      total: 101,
      next_cursor: "more",
      list_revision: "10",
    })
    .mockResolvedValueOnce({
      items: raw.slice(100),
      total: 101,
      list_revision: "10",
    });
  const previous = reverseTaskQuery(read, "N", scope, accept, fail);
  const visible = () =>
    noteTaskRows("N", accept.mock.lastCall![0], cache).members.map((t) => t.id);
  await previous.load();
  expect(visible()).toEqual(raw.slice(0, 100).map((t) => t.id));
  await previous.load();
  expect(visible()).toEqual(raw.map((t) => t.id));
  previous.close();
  let release!: (page: object) => void;
  const stale = reverseTaskQuery(
    () =>
      new Promise((resolve) => {
        release = resolve;
      }),
    "N",
    scope,
    accept,
    fail,
  );
  const pending = stale.load();
  stale.close();
  const latest = reverseTaskQuery(
    async () => ({ items: raw.slice(1), total: 100, list_revision: "11" }),
    "N",
    scope,
    accept,
    fail,
  );
  await latest.load();
  release({
    items: raw.slice(0, 100),
    total: 101,
    next_cursor: "more",
    list_revision: "10",
  });
  await pending;
  expect(visible()).toEqual(raw.slice(1).map((t) => t.id));
  expect(accept.mock.lastCall?.slice(1)).toEqual([100, ""]);
  expect(accept).toHaveBeenCalledTimes(3);
  expect(fail).not.toHaveBeenCalled();
});

it("shows added notes in library order and missing notes in selection order", async () => {
  const { noteAdditions } = await import("../src/components/TaskSources");
  mockTasks();
  const sample = (await server.loadServer()).notes[0];
  const notes = ["a", "b", "c"].map((id) => ({ ...sample, id }));
  const add = ["c", "hidden", "a", "gone"];
  const result = noteAdditions(notes, add);
  expect(result.selected).toEqual([notes[0], notes[2]]);
  expect(result.missing).toEqual(["hidden", "gone"]);
  expect([...result.ids]).toEqual(add);
  expect(noteAdditions(notes.slice(1), add).missing).toEqual(["hidden", "a", "gone"]);
});

it("checks conflicts and grants before reusing a task as its own selection", async () => {
  const { noteTaskRows, noteTaskVersion } = await import("../src/data/tasks");
  mockTasks();
  const task = (await server.loadServer()).tasks[0];
  const rows = noteTaskRows("A", [task], []);
  const edges = vi.spyOn(task.links!, "some");
  expect(rows.available(task)).toBe(true);
  expect(edges).not.toHaveBeenCalled();
  edges.mockRestore();
  expect(rows.available({ ...task })).toBe(true);
  expect(rows.available({ ...task, links: [] })).toBe(false);
  const denied = { ...task, editToken: "" };
  expect(noteTaskRows("A", [denied], []).available(denied)).toBe(false);
  const known = new Set([noteTaskVersion("A", task)]);
  expect(noteTaskRows("A", [task], [], false, [], known).available(task)).toBe(false);
});

it("only enriches a reverse member from a newer linked row in the same scope", async () => {
  const { noteTaskRows } = await import("../src/data/tasks");
  mockTasks();
  const base = (await server.loadServer()).tasks[0];
  const newer = { ...base, title: "updated", revision: "8", editToken: "new" };
  const other = { ...newer, id: "other" };
  expect(noteTaskRows("A", [base], [other, newer]).members).toEqual([newer]);
  for (const invalid of [
    { ...newer, revision: "7" },
    { ...newer, revision: "6" },
    { ...newer, scope: { ...base.scope!, library_epoch: "old" } },
    { ...newer, editToken: undefined },
    { ...newer, links: [] },
  ])
    expect(noteTaskRows("A", [base], [invalid, other]).members).toEqual([base]);
});

it("blocks an old choice only after the final page and requires a new command from the refreshed task", async () => {
  const { noteTaskRows, readTask, submitTask } = await import(
    "../src/data/tasks"
  );
  const { scope } = mockTasks();
  const wire = (id: string, revision: string, linked: boolean) => ({
    ...scope,
    id,
    title: id,
    revision,
    edit_token: id + "-" + revision,
    note_ids: linked ? ["N"] : [],
    note_links: linked
      ? [{ note_id: "N", is_broken: false, reason: null }]
      : [],
  });
  const original = readTask(wire("T1", "1", false));
  const replay = wire("T1", "2", true);
  const current = readTask(wire("T1", "3", false));
  const linked = wire("T1", "4", true);
  const api = vi
    .fn()
    .mockRejectedValueOnce(Error("lost"))
    .mockResolvedValueOnce({ state: "unknown" })
    .mockResolvedValueOnce({ result: replay })
    .mockResolvedValueOnce(linked)
    .mockResolvedValueOnce(wire("T1", "5", false));
  const add = { type: "task.patch" as const, task: original, add: ["N"] };
  await expect(submitTask(add, api)).rejects.toThrow("结果未确认");
  const choice = readTask(await submitTask(add, api));
  const cache = [choice, readTask(wire("unrelated", "1", false))];
  const members = Array.from({ length: 101 }, (_, i) =>
    readTask(wire("S" + i, "1", true)),
  );
  const partial = noteTaskRows("N", members.slice(0, 100), cache, false);
  expect(partial.available(choice)).toBe(true);
  expect(partial.conflicts.size).toBe(0);
  expect(partial.members).toHaveLength(100);
  expect(
    noteTaskRows(
      "N",
      [...members.slice(0, 100), choice],
      cache,
      true,
    ).available(choice),
  ).toBe(true);
  const complete = noteTaskRows("N", members, cache, true);
  expect(complete.conflicts).toEqual(new Set(["T1"]));
  expect(complete.available(choice)).toBe(false);
  expect(complete.rows.get("T1")).toBe(choice);
  expect(complete.members).toEqual(members);
  const changed = noteTaskRows("N", [choice], cache, false, [current]);
  expect(changed.conflicts.has(choice.id)).toBe(true);
  expect(changed.available(choice)).toBe(false);
  const fresh = noteTaskRows("N", members, cache, true, [current]);
  expect(fresh.available(choice)).toBe(false);
  expect(fresh.available(current)).toBe(true);
  expect(fresh.rows.get("unrelated")).toBe(cache[1]);
  expect(fresh.rows.get("T1")).toBe(current);
  expect(api).toHaveBeenCalledTimes(3);
  const saved = readTask(await submitTask({ ...add, task: current }, api));
  const next = noteTaskRows("N", [saved], [saved], true, [current]);
  expect(next.available(current)).toBe(false);
  expect(next.available(saved)).toBe(true);
  await submitTask({ type: "task.patch", task: saved, remove: ["N"] }, api);
  const writes = api.mock.calls
    .filter(([, options]) => options?.method === "PATCH")
    .map(([, options]) => JSON.parse(options.body));
  expect(
    writes.map((w) => [
      w.expected_revision,
      w.edit_token,
      w.add_note_ids,
      w.remove_note_ids,
    ]),
  ).toEqual([
    ["1", "T1-1", ["N"], undefined],
    ["3", "T1-3", ["N"], undefined],
    ["4", "T1-4", undefined, ["N"]],
  ]);
  expect(new Set(writes.map((w) => w.operation_id)).size).toBe(3);
  expect(api.mock.calls[2][0]).toContain(
    "/operations/" + writes[0].operation_id,
  );
  expect(choice).toEqual(readTask(replay));
});

it("retains a confirmed conflict for the exact note and task version while reloading", async () => {
  const { noteTaskRows, noteTaskVersion } = await import("../src/data/tasks");
  mockTasks();
  const task = (await server.loadServer()).tasks[0];
  const conflict = noteTaskRows("A", [], [task], true);
  expect(conflict.conflicts.has(task.id)).toBe(true);
  const known = new Set([noteTaskVersion("A", task)]);
  const unrelated = { ...task, id: "U" };
  for (const page of [[], [unrelated]]) {
    const cached = [unrelated, { ...task }];
    expect(noteTaskRows("A", page, cached).available(task)).toBe(true);
    const next = noteTaskRows("A", page, cached, false, [], known);
    expect(next.available(task)).toBe(false);
    expect(next.available(unrelated)).toBe(true);
    expect(
      noteTaskRows("C", page, cached, false, [], known).available(task),
    ).toBe(true);
  }
  const fresh = { ...task, revision: "8", editToken: "fresh", links: [] };
  const read = noteTaskRows("A", [], [task], false, [fresh], known);
  expect(read.available(task)).toBe(false);
  expect(read.available(fresh)).toBe(true);
  expect(
    noteTaskVersion("A", {
      ...task,
      scope: { ...task.scope!, library_epoch: "other" },
    }),
  ).not.toBe(noteTaskVersion("A", task));
});

it("applies a task window in original front-insert order and keeps newer shared rows", async () => {
  const { scope } = mockTasks();
  const first = await server.synchronize();
  const db = await (await import("../src/data/note-cache")).local;
  const cache = await db.get("state", "cache");
  const task = first.data!.tasks[0];
  const ids = ["T", "new", "removed", "last", "old", "new"];
  const row = (id: string, revision: string) => ({ ...task, id, revision });
  const existing = [task, row("removed", "1"), row("old", "8")];
  first.data!.tasks = existing;
  cache.data.tasks = [row("new", "10"), ...existing];
  await db.put("state", cache, "cache");
  const base = fetch;
  const requests: string[] = [];
  vi.stubGlobal("fetch", async (url: string, options: RequestInit) => {
    if (url.includes("/sync/changes?"))
      return Response.json({
        data: {
          items: ids.map((entity_id) => ({ entity_type: "task", entity_id })),
          next_cursor: "two",
          has_more: false,
        },
      });
    if (!url.includes("/tasks/")) return base(url, options);
    const id = url.split("/").at(-1)!;
    requests.push(id);
    return Response.json({
      data: {
        ...scope,
        id,
        title: "updated " + id,
        revision: id === "removed" ? "2" : "7",
        note_ids: [],
        cancelled_at: id === "removed" ? "now" : null,
      },
    });
  });
  const next = (await server.synchronize()).data!;
  expect(requests).toEqual(ids.slice(0, 5));
  expect(next.tasks.map((t) => t.id)).toEqual(["last", "new", "T", "old"]);
  expect(next.tasks[2].title).toBe("T");
  expect(next.tasks[3].revision).toBe("8");
  expect(next.taskCounts).toBeUndefined();
  const shared = await db.get("state", "cache");
  expect(shared.data.tasks.map((t: typeof task) => [t.id, t.revision])).toEqual([
    ["last", "7"],
    ["new", "10"],
    ["T", "7"],
    ["old", "8"],
  ]);
});

it("checks synchronized task state again when a queued panel patch reaches the transport", async () => {
  const { selectionChanged } = await import("../src/data/tasks");
  const { scope, writes } = mockTasks();
  const data = await server.loadServer();
  const task = data.tasks[0];
  await server.synchronize();
  const original = globalThis.fetch;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, options: RequestInit = {}) => {
      if (url.includes("/sync/changes?"))
        return Response.json({
          data: {
            items: [{ entity_type: "task", entity_id: task.id }],
            next_cursor: "2",
            has_more: false,
          },
        });
      if (url.endsWith("/tasks/T") && !options.method)
        return Response.json({
          data: {
            ...scope,
            id: task.id,
            title: task.title,
            revision: "8",
            note_ids: [],
            note_links: [],
            edit_token: "new",
          },
        });
      return original(url, options);
    }),
  );
  const latest = (await server.synchronize()).data!;
  expect(latest.tasks[0].revision).toBe("8");
  expect(selectionChanged("A", task, data)).toBe(false);
  expect(selectionChanged("A", task, { ...latest, tasks: [] })).toBe(false);
  expect(selectionChanged("A", latest.tasks[0], data)).toBe(false);
  expect(selectionChanged("A", task, latest)).toBe(true);
  await expect(
    server.executeServer({
      type: "task.patch",
      task,
      remove: ["A"],
      verifySelection(snapshot) {
        if (selectionChanged("A", task, snapshot))
          throw Error("stale selection");
      },
    }),
  ).rejects.toThrow("stale selection");
  expect(writes).toHaveLength(0);
});

it("only accepts a strictly newer complete shared task from the original scope", async () => {
  const { taskSelectionBatch } = await import("../src/data/tasks");
  mockTasks();
  const task = (await server.loadServer()).tasks[0];
  const newer = { ...task, revision: "10", editToken: "new" };
  const batch = taskSelectionBatch([task]);
  for (const row of [
    { ...newer, id: "other" },
    { ...newer, scope: { ...task.scope!, library_id: "other" } },
    { ...newer, scope: { ...task.scope!, library_epoch: "other" } },
    { ...newer, revision: task.revision },
    { ...newer, revision: "6" },
    { ...newer, editToken: "" },
    { ...newer, links: undefined },
    { ...newer, links: [] },
    { ...newer, title: "" },
    ...["010", "1e2", "0x10", "10 ", "18446744073709551616", 10].map(
      (revision) => ({ ...newer, revision: revision as string }),
    ),
  ]) {
    batch.observe([row]);
    expect(batch.stale.size).toBe(0);
  }
  for (const [from, to, stale] of [
    ["8", "10", true],
    ["10", "8", false],
    ["9007199254740992", "9007199254740993", true],
    ["9007199254740993", "9007199254740992", false],
    ["0", "1", true],
    ["18446744073709551614", "18446744073709551615", true],
    ["9999999999999999999", "10000000000000000000", true],
    ["0", "99999999999999999999", false],
  ] as const) {
    const original = { ...task, revision: from };
    const check = taskSelectionBatch([original]);
    check.observe([{ ...newer, revision: to }]);
    expect(check.stale.has(original)).toBe(stale);
  }
});

it.each(["shared", "blind", "receipt", "unknown"])(
  "checks shared task evidence after the original receipt without adopting another page's window (%s)",
  async (mode) => {
    const { taskSelectionBatch, selectionChanged, readTask } = await import(
      "../src/data/tasks"
    );
    const { scope } = mockTasks();
    await server.loadServer();
    const data = (await server.synchronize()).data!;
    const task = data.tasks[0];
    await server.draftPut(note.id, note.title, "newdraft");
    const row = {
      ...scope,
      id: "U",
      title: "U",
      description: "",
      plan_kind: "none",
      note_ids: [],
      note_links: [],
      revision: "1",
      edit_token: "U-1",
    };
    const u = readTask(row);
    const revisions = new Map<string, bigint>();
    const batch = taskSelectionBatch([u, task], revisions);
    const remove = {
      type: "task.patch" as const,
      task,
      batch,
      remove: ["A"],
      verifySelection(latest: typeof data, stale = false) {
        if (stale || selectionChanged("A", task, latest))
          throw Error("stale selection");
      },
    };
    vi.resetModules();
    const { local, rememberBodies } = await import("../src/data/note-cache");
    const db = await local;
    const requests: string[] = [];
    const original = fetch;
    const pending = mode === "receipt" || mode === "unknown";
    let operation = "";
    let committed = false;
    vi.stubGlobal("fetch", async (url: string, options: RequestInit) => {
      const path = url.replace("/api/v1", "");
      requests.push(path);
      const body = options.body && JSON.parse(String(options.body));
      if (path === "/tasks/U") {
        const saved = Response.json({
          data: {
            ...row,
            revision: "2",
            edit_token: "U-2",
            note_ids: ["A"],
            note_links: [{ note_id: "A", is_broken: false, reason: null }],
          },
        });
        // U 已成功，送达前另一页单独提交新窗口。
        if (mode !== "blind") {
          const newer = { ...task, revision: "9", editToken: "other" };
          const other = {
            ...data,
            tasks: [newer, { ...newer, id: "unseen" }],
            notes: [{ ...data.notes[0], revision: "2", body: "other" }],
          };
          await rememberBodies(other, epoch, {
            data: other,
            library: scope.library_id,
            cursor: "other",
          });
        }
        return saved;
      }
      if (path === "/tasks/T") {
        expect(body).toMatchObject({
          ...scope,
          expected_revision: "7",
          edit_token: "original",
          remove_note_ids: ["A"],
        });
        if (pending) {
          operation = body.operation_id;
          throw TypeError("lost");
        }
        return Response.json(
          { error: { code: "REVISION_CONFLICT" } },
          { status: 409 },
        );
      }
      if (path.startsWith("/operations/"))
        return Response.json({
          data: committed
            ? {
                state: "committed",
                result: {
                  ...row,
                  id: task.id,
                  title: task.title,
                  revision: "8",
                  edit_token: "T-8",
                  note_ids: ["B", "C"],
                  note_links: task.links!.slice(1),
                },
              }
            : { state: "unknown" },
        });
      if (path.startsWith("/sync/changes?"))
        return Response.json({ data: { items: [], next_cursor: "cursor" } });
      return original(url, options);
    });
    if (pending) {
      await expect(server.executeServer(remove)).rejects.toThrow("结果未确认");
      committed = mode === "receipt";
    }
    requests.length = 0;
    const result = await server.executeServer({
      type: "task.patch",
      task: u,
      batch,
      add: ["A"],
    });
    expect(result.notes).toEqual(data.notes);
    expect(result.tasks.map((t) => t.id)).toEqual(["U", "T"]);
    expect(result.tasks[1].revision).toBe("7");
    const retry = server.executeServer(remove);
    if (pending) {
      if (committed) {
        const saved = (await retry).tasks[0];
        expect(saved.revision).toBe("8");
        // 新一批撤销的依据是解除回执 r8。即使共享页被换出，仍记得 U 写回见过 r9。
        const undo = taskSelectionBatch([saved], revisions, true);
        expect(undo.stale.has(saved)).toBe(true);
        await expect(
          server.executeServer({
            type: "task.patch",
            task: saved,
            add: ["A"],
            batch: undo,
            verifySelection(_, stale) {
              if (stale) throw Error("stale undo");
            },
          }),
        ).rejects.toThrow("stale undo");
      } else await expect(retry).rejects.toThrow("stale selection");
      expect(operation).toBeTruthy();
      expect(requests).toEqual([
        "/tasks/U",
        "/operations/" + operation + "?library_epoch=" + epoch,
      ]);
    } else if (mode === "shared") {
      await expect(retry).rejects.toThrow("stale selection");
      expect(requests).toEqual(["/tasks/U"]);
    } else {
      await expect(retry).rejects.toMatchObject({ status: 409 });
      expect(requests).toEqual(["/tasks/U", "/tasks/T"]);
    }
    expect((await server.draftGet(note.id)).body).toBe("newdraft");
    const cache = await db.get("state", "cache");
    expect(cache.data.tasks[0]).toMatchObject({
      id: "U",
      revision: "2",
      noteId: "A",
    });
    if (mode !== "blind") {
      expect(cache.data.tasks[1].revision).toBe("9");
      expect(cache.data.tasks[2].id).toBe("unseen");
      expect(cache.cursor).toBe("other");
      expect((await db.get("bodies", epoch + ":" + note.id)).note.body).toBe(
        "other",
      );
    }
    await server.synchronize();
    expect(requests.at(-1)).toContain("cursor=cursor");
  },
);

it.each(["committed", "unknown"])(
  "checks the pending link undo before considering newer shared evidence (%s)",
  async (outcome) => {
    const { pendingLinkUndo, taskSelectionBatch } = await import(
      "../src/data/tasks"
    );
    const { local, rememberBodies } = await import("../src/data/note-cache");
    const { scope, writes, lose } = mockTasks();
    const data = await server.loadServer();
    const task = data.tasks[0];
    const revisions = new Map<string, bigint>();
    const undo = () =>
      server.executeServer({
        type: "task.patch",
        task,
        add: ["N"],
        batch: taskSelectionBatch([task], revisions, true),
        verifySelection(_, stale) {
          if (stale) throw Error("stale undo");
        },
      });
    lose(true, true);
    await expect(undo()).rejects.toThrow("结果未确认");
    expect(pendingLinkUndo(task, "N")).toBe(true);
    expect(pendingLinkUndo(task, "A")).toBe(false);
    expect(writes[0].body).toEqual({
      ...scope,
      expected_revision: "7",
      edit_token: "original",
      operation_id: expect.any(String),
      add_note_ids: ["N"],
      fields: {},
    });
    const other = {
      ...data,
      tasks: [{ ...task, revision: "9", editToken: "newer" }],
    };
    await rememberBodies(other, epoch, {
      data: other,
      library: scope.library_id,
    });
    lose(false, outcome === "unknown");
    const pending = undo();
    if (outcome === "committed")
      expect((await pending).tasks[0].revision).toBe("8");
    else await expect(pending).rejects.toThrow("stale undo");
    expect(pendingLinkUndo(task, "N")).toBe(outcome === "unknown");
    const receipts = vi
      .mocked(fetch)
      .mock.calls.filter(([url]) => String(url).includes("/operations/"));
    expect(receipts.map(([url]) => url)).toEqual(
      Array(2).fill(
        "/api/v1/operations/" +
          writes[0].body.operation_id +
          "?library_epoch=" +
          epoch,
      ),
    );
    expect(writes).toHaveLength(1);
    const cache = await (await local).get("state", "cache");
    expect(cache.data.tasks[0].revision).toBe("9");
  },
);

it("retains a later input and promotes only the matching chain on a delayed receipt", async () => {
  const { persist } = await import("../src/data/edit-session");
  const original = (await server.loadServer()).notes[0];
  const a = openEditor(original),
    other = openEditor(original);
  const fetchOriginal = fetch;
  let release!: () => void;
  let started!: () => void;
  const sent = new Promise<void>((resolve) => (started = resolve));
  const wait = new Promise<void>((resolve) => (release = resolve));
  vi.stubGlobal("fetch", async (url: string, options: RequestInit) => {
    const result = await fetchOriginal(url, options);
    if (url.endsWith("/content")) {
      started();
      await wait;
    }
    return result;
  });
  const request = server.executeServer({
    type: "note.content",
    session: a,
    id: note.id,
    title: "A",
    body: "A",
    manual: false,
  });
  await sent;
  await persist(a, { title: "B", body: "B" });
  await persist(other, { title: "other", body: "B" });
  release();
  await request;
  vi.resetModules();
  server = await loadClient();
  await server.loadServer();
  const drafts = await server.listDrafts();
  expect(drafts.find((d) => d.key === a.key)).toMatchObject({
    body: "B",
    seq: 2,
    origin: { edit_token: "t2", base_revision: "2", base_content_hash: "h2" },
  });
  expect(drafts.find((d) => d.key === other.key)).toMatchObject({
    body: "B",
    seq: 1,
    origin: { edit_token: "t1" },
  });
  await server.executeServer({
    type: "note.content",
    session: a,
    id: note.id,
    title: "B",
    body: "B",
    manual: false,
  });
  expect(
    calls.filter((c) => c.path.endsWith("/content")).at(-1)?.body,
  ).toMatchObject({
    base_revision: "2",
    edit_token: "t2",
    base_content_hash: "h2",
  });
});

it("saves an unsent successor after lost A, without rebasing it on C", async () => {
  const { persist } = await import("../src/data/edit-session");
  const session = openEditor((await server.loadServer()).notes[0]);
  const fetchOriginal = fetch;
  let receipt: any;
  vi.stubGlobal("fetch", async (url: string, opts: RequestInit) => {
    if (url.endsWith("/content")) {
      if (!receipt) {
        receipt = (await (await fetchOriginal(url, opts)).json()).data;
        offline = true;
        throw new TypeError("lost");
      }
      const body = JSON.parse(String(opts.body));
      expect(body.base_revision).toBe("2");
      expect(body.edit_token).toBe("t2");
      return Response.json(
        { error: { code: "REVISION_CONFLICT" } },
        { status: 409 },
      );
    }
    if (url.includes("/operations/"))
      return Response.json({ data: { state: "committed", result: receipt } });
    return fetchOriginal(url, opts);
  });
  await expect(
    server.executeServer({
      type: "note.content",
      session,
      id: note.id,
      title: "A",
      body: "A",
      manual: false,
    }),
  ).rejects.toThrow();
  const op = await persist(session, { title: "B", body: "B" }, false);
  offline = false;
  note.revision = "3";
  note.markdown = "C";
  vi.resetModules();
  server = await loadClient();
  await server.loadServer();
  await server.flush();
  const saved = await server.exportLocalDrafts();
  expect(saved.drafts[0]).toMatchObject({
    body: "B",
    origin: { edit_token: "t2" },
  });
  expect(saved.outbox).toHaveLength(1);
  expect(saved.outbox[0]).toMatchObject({
    operation_id: op,
    blocked_reason: expect.any(String),
  });
  expect(note.markdown).toBe("C");
});

it("keeps the dialog's original grant separate from the visible note id", async () => {
  const original = (await server.loadServer()).notes[0];
  const newer = { ...original, title: "重载后的标题", revision: "2" };
  const patch = { favorite: true };
  expect(server.patchNote(newer, patch).original).toBe(newer);
  const command = server.patchNote(newer, patch, original);
  expect(command.original).toBe(original);
  expect(command.patch).toEqual(patch);
  const changed = server.patchNote({ ...newer, id: "another" }, patch, original);
  await expect(server.executeServer(changed)).rejects.toThrow("请重新打开笔记");
  expect(calls.some((c) => c.path.endsWith("/favorite"))).toBe(false);
});

it("sends each flag independently and preserves the draft across reload and epoch change", async () => {
  const { persist } = await import("../src/data/edit-session");
  const original = (await server.loadServer()).notes[0];
  const session = openEditor(original);
  await persist(session, { title: "B", body: "local" });
  const before = await server.listDrafts();
  const fetchOriginal = fetch;
  const flags: any[] = [];
  vi.stubGlobal("fetch", async (url: string, opts: RequestInit) => {
    if (url.endsWith("/pin") || url.endsWith("/favorite")) {
      const body = JSON.parse(String(opts.body));
      flags.push({ url, body });
      note.revision = String(Number(note.revision) + 1);
      if (url.endsWith("/pin")) note.is_pinned = body.value;
      else note.is_favorite = body.value;
      return Response.json({ data: { id: note.id, library_epoch: epoch } });
    }
    return fetchOriginal(url, opts);
  });
  for (const patch of [
    { pinned: true },
    { pinned: false },
    { favorite: true },
    { favorite: false },
  ]) {
    const current = (await server.loadServer()).notes[0];
    await server.executeServer({
      type: "note.meta",
      original: current,
      id: note.id,
      patch,
    });
    expect(await server.listDrafts()).toEqual(before);
  }
  expect(flags.map((r) => r.body.value)).toEqual([true, false, true, false]);
  expect(calls.some((c) => c.path.endsWith("/content"))).toBe(false);
  vi.resetModules();
  server = await loadClient();
  epoch = "epoch-b";
  await server.loadServer();
  await expect(
    server.executeServer({
      type: "note.meta",
      original,
      id: note.id,
      patch: { favorite: true },
    }),
  ).rejects.toThrow("隔离");
  expect(flags).toHaveLength(4);
  expect(await server.listDrafts()).toEqual(before);
});

it("deduplicates the same root creation across shell and library", async () => {
  const fetchOriginal = fetch;
  const created: any[] = [];
  vi.stubGlobal("fetch", async (url: string, options: RequestInit) => {
    if (url === "/api/v1/notes" && options.method === "POST") {
      const body = JSON.parse(String(options.body));
      created.push(body);
      return Response.json({ data: { ...body, id: note.id } });
    }
    return fetchOriginal(url, options);
  });
  const blank = {
    ...(await server.loadServer()).notes[0],
    body: "",
    title: "未命名笔记",
  };
  const inputs = ["first", "second"].map((id) => Object.freeze({ ...blank, id }));
  await Promise.all(
    inputs.map((note) => server.executeServer({ type: "note.create", note })),
  );
  expect(created).toHaveLength(1);
  expect(created[0].folder_id).toBe("root-a");
  expect(created[0]).not.toHaveProperty("favorite");
  expect(server.resolveCreated(inputs[1])).toBe(note.id);
  expect(server.resolveCreated(inputs[0])).toBe(note.id);
  expect(server.resolveCreated({ ...inputs[1] })).toBe("second");
  expect(server.resolveCreated(inputs[1])).toBe(note.id);
});

it("queries a lost flag receipt, retries only the original operation and leaves an old outbox isolated", async () => {
  const { local } = await import("../src/data/note-cache");
  const original = (await server.loadServer()).notes[0];
  await (
    await local
  ).put("outbox", {
    operation_id: "old",
    note_id: note.id,
    library_epoch: epoch,
    markdown: "old",
  });
  const fetchOriginal = fetch;
  const requests: any[] = [];
  vi.stubGlobal("fetch", async (url: string, options: RequestInit) => {
    if (url.endsWith("/pin")) {
      requests.push(JSON.parse(String(options.body)));
      if (requests.length === 1) throw new TypeError("lost");
      note.is_pinned = true;
      note.revision = "2";
      return Response.json({ data: { id: note.id, library_epoch: epoch } });
    }
    return fetchOriginal(url, options);
  });
  await server.executeServer({
    type: "note.meta",
    original,
    id: note.id,
    patch: { pinned: true },
  });
  expect(requests).toHaveLength(2);
  expect(requests[0]).toEqual(requests[1]);
  expect(
    calls.find((c) => c.path === "/operations/" + requests[0].operation_id),
  ).toBeDefined();
  await server.flush();
  expect((await server.exportLocalDrafts()).outbox[0].blocked_reason).toContain(
    "隔离",
  );
  expect(calls.some((c) => c.path.endsWith("/content"))).toBe(false);
});

it("keeps the original time bounds, requests one page and exposes uncached attachment hits", async () => {
  await server.loadServer();
  const queries: URLSearchParams[] = [];
  const mock = vi.mocked(fetch);
  mock.mockImplementation(async (input) => {
    const query = new URL(String(input), "http://localhost").searchParams;
    queries.push(query);
    return Response.json({
      data: {
        items: [
          {
            ...note,
            id: "uncached",
            note_id: "uncached",
            path: ["收集"],
            reason: "attachment",
            attachments: [{ asset_id: "a", name: "S3.txt" }],
          },
        ],
        next_cursor: query.has("cursor") ? null : "fixed",
      },
    });
  });
  const page = () => new AbortController().signal;
  const first = await server.searchServer(
    "S3",
    "all",
    "",
    false,
    "time",
    page(),
    "7",
    "30",
  );
  expect(queries).toHaveLength(1);
  expect(first.items[0].origin).toBeUndefined();
  expect(first.items[0].attachments[0].asset_id).toBe("a");
  await server.searchServer(
    "S3",
    "all",
    "",
    false,
    "time",
    page(),
    "7",
    "30",
    first.next,
  );
  expect(queries[1].get("cursor")).toBe("fixed");
  for (const key of ["updated_since", "created_since"])
    expect(queries[1].get(key)).toBe(queries[0].get(key));
  await expect(
    server.searchServer("", "all", "gone", false, "time", page()),
  ).rejects.toThrow("标签");
  expect(queries).toHaveLength(2);
});

it.each([
  ["note_markdown", true, "GuLuNote-export.zip"],
  ["note_pdf", true, "GuLuNote-export.pdf"],
  ["folder_zip", true, "GuLuNote-folder.zip"],
  ["project_zip", true, "GuLuNote-project.zip"],
  ["project_zip", false, "GuLuNote-project.zip"],
] as const)("downloads %s with include_assets=%s only after completion", async (kind, assets, name) => {
  const file = { href: "", download: "", click: vi.fn(), remove: vi.fn() };
  const append = vi.fn();
  vi.stubGlobal("document", { createElement: () => file, body: { append } });
  vi.useFakeTimers();
  try {
    const paths: string[] = [];
    vi.mocked(fetch).mockImplementation(async (url, options) => {
      const path = String(url).replace("/api/v1", "");
      paths.push(path);
      if (path === "/exports") {
        expect(options?.method).toBe("POST");
        expect(JSON.parse(String(options?.body))).toMatchObject({
          kind, include_assets: assets, target_ids: ["target"], library_epoch: epoch,
        });
        return Response.json({ data: { job_id: "job", transfer_id: "transfer" } });
      }
      expect(path).toBe("/jobs/job");
      return Response.json({ data: { state: paths.length === 2 ? "running" : "succeeded" } });
    });
    const download = kind === "project_zip"
      ? server.exportServer(kind, "target", assets)
      : server.exportServer(kind, "target");
    await vi.advanceTimersByTimeAsync(699);
    expect(file.click).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    const url = "/api/v1/transfers/transfer/download";
    expect(await download).toBe(url);
    expect(paths).toEqual(["/exports", "/jobs/job", "/jobs/job"]);
    expect(file).toMatchObject({ href: url, download: name });
    expect(append).toHaveBeenCalledWith(file);
    expect(file.click).toHaveBeenCalledTimes(1);
    expect(file.remove).toHaveBeenCalledTimes(1);
  } finally {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  }
});

it("stops polling an export at the two-minute deadline and leaves it in background jobs", async () => {
  vi.useFakeTimers();
  try {
    const poll = vi.fn(async () => Response.json({ data: { state: "retry_wait" } }));
    vi.stubGlobal("fetch", poll);
    const result = server.downloadTransfer({ job_id: "export", transfer_id: "pending" });
    const check = expect(result).rejects.toThrow("导出仍在后台处理，请在后台任务完成后下载");
    await vi.advanceTimersByTimeAsync(0);
    expect(poll).toHaveBeenCalledTimes(1);
    vi.setSystemTime(Date.now() + 119300);
    await vi.advanceTimersByTimeAsync(700);
    await check;
    expect(poll).toHaveBeenCalledTimes(1);
  } finally {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  }
});

it.each(["failed", "cancelled", "needs_confirmation"])(
  "does not start a download for a %s export",
  async (state) => {
    const createElement = vi.fn();
    vi.stubGlobal("document", { createElement });
    try {
      vi.mocked(fetch).mockImplementation(async (url) =>
        Response.json({ data: String(url).endsWith("/exports")
          ? { job_id: "job", transfer_id: "transfer" }
          : { state, last_error: "未完成" } }),
      );
      await expect(server.exportServer("note_markdown", "target")).rejects.toThrow("未完成");
      expect(createElement).not.toHaveBeenCalled();
    } finally {
      vi.unstubAllGlobals();
    }
  },
);

it("keeps reference proofs separate from home previews and loaded bodies", async () => {
  const scope = { library_id: "lib", library_epoch: epoch, tree_revision: "1" };
  const row = {
    ...scope, ...note, content_hash: "h1", authorization_version: "1",
    edit_token: "t1", folder_path: [],
  };
  vi.mocked(fetch).mockImplementation(async (url) =>
    Response.json({
      data: String(url).includes("home=true")
        ? { ...scope, recent: [row], pinned: [], totals: { recent: 1, pinned: 0, inbox: 1 } }
        : { ...scope, items: [row] },
    }),
  );
  const [ref] = await server.noteHeaders([note.id]);
  const [home] = (await server.readHome()).recent;
  for (const header of [ref, home])
    expect(header).toMatchObject({
      id: note.id, body: "", bodyLoaded: false, cached: false, folderId: null, section: "inbox",
    });
  expect(ref.origin?.edit_token).toBe("t1");
  expect(home.origin).toBeUndefined();
  expect((await server.ensureServerNote(note.id)).notes[0]).toMatchObject({
    body: note.markdown, bodyLoaded: true, cached: true, origin: ref.origin,
  });
});

it("rebuilds after a rejected sync cursor without losing a draft", async () => {
  const original = (await server.loadServer()).notes[0];
  const { local, rememberBodies } = await import("../src/data/note-cache");
  const { persist } = await import("../src/data/edit-session");
  const session = openEditor(original);
  await persist(session, { title: "本机", body: "B" });
  await rememberBodies(
    { notes: [], assets: [], versions: [] },
    epoch,
    { data: await server.loadServer(), cursor: "invalid" },
  );
  const mock = vi.mocked(fetch),
    base = mock.getMockImplementation()!;
  mock.mockImplementation(async (input, options) => {
    if (String(input).includes("sync/changes"))
      return Response.json(
        { error: { code: "INVALID_CURSOR" } },
        { status: 422 },
      );
    return base(input, options);
  });
  const result = await server.synchronize();
  expect(result.message).toContain("重新读取");
  expect((await (await local).get("drafts", session.key)).body).toBe("B");
});

it("promotes the complete A/B/C offline suffix through reload and persists the receipt for C", async () => {
  const { persist } = await import("../src/data/edit-session");
  const editor = openEditor((await server.loadServer()).notes[0]);
  offline = true;
  for (const body of ["A", "B", "C"])
    await persist(editor, { body, title: body }, false);
  await expect(server.flush()).rejects.toThrow();
  vi.resetModules();
  server = await loadClient();
  offline = false;
  await server.loadServer();
  expect(await server.flush()).toBe(3);
  expect(
    calls
      .filter((c) => c.path.endsWith("/content"))
      .map((c) => [c.body.markdown, c.body.edit_token, c.body.client_seq]),
  ).toEqual([
    ["A", "t1", "1"],
    ["B", "t2", "2"],
    ["C", "t3", "3"],
  ]);
  vi.resetModules();
  server = await loadClient();
  expect((await server.loadServer()).notes[0].body).toBe("C");
  expect(await server.pending()).toBe(0);
  expect(await server.listDrafts()).toHaveLength(0);
  const { local } = await import("../src/data/note-cache");
  expect((await (await local).get("state", editor.key)).accepted).toBe(3);
});
it("stops at an ambiguous offline fork and retains both unsent versions", async () => {
  const { persist } = await import("../src/data/edit-session");
  const db = await (await import("../src/data/note-cache")).local;
  const editor = openEditor((await server.loadServer()).notes[0]);
  await persist(editor, { title: "A", body: "A" }, false);
  const second = await persist(editor, { title: "B", body: "B" }, false);
  const row = await db.get("outbox", second!);
  await db.put("outbox", {
    ...row,
    operation_id: "fork",
    body: { ...row.body, operation_id: "fork", markdown: "C" },
  });
  expect(await server.flush()).toBe(1);
  expect(note.markdown).toBe("A");
  const exported = await server.exportLocalDrafts();
  expect(exported.outbox).toHaveLength(2);
  expect(exported.outbox.map((op) => op.body.markdown).sort()).toEqual(["B", "C"]);
  for (const op of exported.outbox) {
    expect(op.sent).toBe(false);
    expect(op.body.edit_token).toBe("t1");
    expect(op.blocked_reason).toContain("断开");
  }
  expect(exported.drafts[0].body).toBe("B");
});

it("does not relink a successor when the same parent forks on a later page", async () => {
  const { acknowledge, persist } = await import("../src/data/edit-session");
  const db = await (await import("../src/data/note-cache")).local;
  const editor = openEditor((await server.loadServer()).notes[0]);
  const id = (await persist(editor, { title: "A", body: "A" }, false))!;
  const nextId = (await persist(editor, { title: "B", body: "B" }, false))!;
  const first = { ...await db.get("outbox", id), sent: true };
  await db.put("outbox", first);
  await db.put("state", { token: "lease" }, "sender");
  const next = await db.get("outbox", nextId);
  const fork = {
    ...next, operation_id: "z", body: { ...next.body, operation_id: "z", markdown: "C" },
  };
  await db.put("outbox", fork);
  for (let i = 0; i < 96; i++)
    await db.put("outbox", { key: "other", operation_id: "x" + i });
  await acknowledge(first, {
    ...first.body, id: editor.noteId, accepted_client_seq: first.body.client_seq,
    revision: "2", content_hash: "h2", edit_token: "t2",
  }, "lease");
  expect(await db.get("outbox", id)).toBeUndefined();
  expect(await db.get("outbox", nextId)).toEqual(next);
  expect(await db.get("outbox", "z")).toEqual(fork);
  expect((await db.get("drafts", editor.key)).body).toBe("B");
});

it("rechecks the original queue under lease and keeps input arriving during delivery", async () => {
  const { persist } = await import("../src/data/edit-session");
  const editor = openEditor((await server.loadServer()).notes[0]);
  await persist(editor, { title: "A", body: "A" }, false);
  const base = fetch;
  let release!: () => void;
  let start!: () => void;
  const waiting = new Promise<void>((resolve) => (release = resolve));
  const started = new Promise<void>((resolve) => (start = resolve));
  vi.stubGlobal("fetch", async (path: string, options: RequestInit) => {
    if (path.endsWith("/content")) {
      start();
      await waiting;
    }
    return base(path, options);
  });
  const writing = server.flush();
  await started;
  expect(server.flush()).toBe(writing);
  await persist(editor, { title: "B", body: "B" }, false);
  vi.resetModules();
  const peer = await loadClient();
  await expect(peer.flush()).rejects.toThrow("另一页面正在同步");
  release();
  expect(await writing).toBe(1);
  expect(note.markdown).toBe("A");
  const saved = await peer.exportLocalDrafts();
  expect(saved.drafts.map((draft) => draft.body)).toEqual(["B"]);
  expect(saved.outbox).toHaveLength(1);
  expect(saved.outbox[0].body).toMatchObject({ edit_token: "t2", markdown: "B" });
  expect(await peer.flush()).toBe(1);
  expect(note.markdown).toBe("B");
  expect(await server.exportLocalDrafts()).toEqual({ drafts: [], outbox: [] });
  expect(calls.filter((c) => c.path.endsWith("/content"))).toHaveLength(2);
});

it("retains a broken predecessor instead of rebasing from GET and allows explicit disposal", async () => {
  const { persist, discardDraft } = await import("../src/data/edit-session");
  const { local } = await import("../src/data/note-cache");
  const editor = openEditor((await server.loadServer()).notes[0]);
  const a = await persist(editor, { title: "A", body: "A" }, false);
  await persist(editor, { title: "B", body: "B" }, false);
  await (await local).delete("outbox", a!);
  note.revision = "9";
  await server.loadServer();
  expect(await server.flush()).toBe(0);
  const rows = await server.exportLocalDrafts();
  expect(rows.outbox[0].blocked_reason).toContain("断开");
  expect(rows.outbox[0].body.edit_token).toBe("t1");
  expect(rows.drafts[0].body).toBe("B");
  await discardDraft(editor.key, editor.seq);
  expect(await server.pending()).toBe(0);
});
it("clears only an owned unsent tail, checks sequence, and keeps an uncertain sent record", async () => {
  const { persist } = await import("../src/data/edit-session");
  const { local } = await import("../src/data/note-cache");
  const editor = openEditor((await server.loadServer()).notes[0]);
  await persist(editor, { title: "A", body: "A" }, false);
  vi.resetModules();
  const other = await import("../src/data/edit-session");
  await other.discardDraft(editor.key, 1);
  const b = await persist(editor, { title: "B", body: "B" }, false);
  const db = await local;
  const row = await db.get("outbox", b!);
  expect(row.after).toBeUndefined();
  await expect(other.discardDraft(editor.key, 1)).rejects.toThrow();
  await db.put("outbox", { ...row, sent: true, blocked_reason: "换代" });
  await expect(other.discardDraft(editor.key, 2)).rejects.toThrow();
  expect(await server.pending()).toBe(1);
  expect((await server.listDrafts())[0].body).toBe("B");
});
it("isolates foreign drafts, including legacy values without key and seq, from current properties", async () => {
  const { persist, discardDraft } = await import("../src/data/edit-session");
  const { assertSettled } = server;
  const { local } = await import("../src/data/note-cache");
  const original = (await server.loadServer()).notes[0];
  const editor = openEditor(original);
  await persist(editor, { title: "A", body: "a" }, false);
  await expect(assertSettled(note.id, original.origin!)).rejects.toThrow();
  const key = epoch + ":legacy:" + note.id;
  await (
    await local
  ).put("drafts", { title: "legacy", body: "old", updatedAt: 1 }, key);
  epoch = "epoch-b";
  const current = (await server.loadServer()).notes[0];
  await assertSettled(note.id, current.origin!);
  expect(await server.draftGet(note.id)).toBeUndefined();
  const legacy = (await server.listDrafts()).find((d) => d.key === key)!;
  expect(legacy.body).toBe("old");
  await expect(
    discardDraft(key, undefined, { ...legacy, body: "other" }),
  ).rejects.toThrow();
  await discardDraft(key, legacy.seq, legacy);
  expect(await server.listDrafts()).toHaveLength(1);
});

it("never recreates a missing folder from a stale rename or move", async () => {
  const base = fetch;
  let exists = true;
  const writes: string[] = [];
  vi.stubGlobal("fetch", async (url: string, options: RequestInit = {}) => {
    const path = new URL(url, "http://localhost").pathname.replace("/api/v1", "");
    if (path === "/folders/root-a/children") {
      const dir = { id: "dir", name: "目录", parent_id: "root-a", revision: "2" };
      return Response.json({ data: { items: exists ? [dir] : [] } });
    }
    if (path === "/folders" && options.method === "POST") {
      writes.push(JSON.parse(String(options.body)).name);
      return Response.json({ data: { id: "new-folder" } });
    }
    return base(url, options);
  });
  const [folder] = (await server.loadServer()).folders;
  exists = false;
  await server.loadServer();
  await expect(server.executeServer({
    type: "folder.save", folder: { ...folder, name: "旧编辑" },
  })).rejects.toThrow("目录已变化");
  expect(writes).toEqual([]);
  await server.executeServer({
    type: "folder.save", create: true,
    folder: { id: "local", section: "inbox", parentId: null, name: "新建" },
  });
  expect(writes).toEqual(["新建"]);
});

it.each(["epoch", "authorization", "management", "same"])(
  "keeps a queued folder creation in its original access during a refresh (%s)",
  async (change) => {
    await server.loadServer();
    const base = fetch;
    const sent: string[] = [];
    vi.stubGlobal("fetch", async (url: string, options: RequestInit = {}) => {
      if (url.endsWith("/folders") && options.method === "POST") {
        sent.push(JSON.parse(String(options.body)).library_epoch);
        return Response.json({ data: { id: "assigned" } });
      }
      const res = await base(url, options);
      if (!url.endsWith("/bootstrap")) return res;
      const body = await res.json();
      if (change === "authorization") body.data.authorization_version = "2";
      if (change === "management") body.data.capabilities.management = false;
      return Response.json(body);
    });
    if (change === "epoch") epoch = "epoch-b";
    const refresh = server.loadServer();
    const command = server.executeServer({
      type: "folder.save", create: true,
      folder: { id: "local", parentId: null, name: "原目录", section: "inbox" },
    });
    const result = await Promise.allSettled([refresh, command]);
    expect(result[0].status).toBe("fulfilled");
    expect(sent).toEqual(change === "same" ? ["epoch-a"] : []);
    if (change === "same") await expect(command).resolves.toBeDefined();
    else await expect(command).rejects.toThrow("权限已变化");
  },
);

it.each(["recycle", "move"])(
  "does not apply an old confirmation in a new session (%s)",
  async (kind) => {
    const base = fetch;
    const writes: string[] = [];
    vi.stubGlobal("fetch", async (url: string, options: RequestInit = {}) => {
      const path = new URL(url, "http://localhost").pathname.replace("/api/v1", "");
      if (path === "/folders/root-a/children")
        return Response.json({ data: { items: [
          { id: "dir", name: "目录", parent_id: "root-a", revision: "2" },
        ] } });
      if (path.endsWith("/impact") || path === "/recycle-previews")
        return Response.json({ data: {
          tree_revision: "1", expected_revision: "2", preview_token: "seen",
          folders: 1, notes: 1, tasks: 1, descendants: 0,
        } });
      if (path.endsWith("/move") || path.endsWith("/trash")) {
        writes.push(path);
        return Response.json({ data: {} });
      }
      return base(url, options);
    });
    const [folder] = (await server.loadServer()).folders;
    const { registerConfirm } = await import("../src/lib/confirm");
    const confirming = vi.fn(async () => {
      epoch = "epoch-b";
      await server.connect();
      return true;
    });
    const dispose = registerConfirm(confirming);
    try {
      const action = server.executeServer(kind === "move"
        ? { type: "folder.save", folder: {
            ...folder, parentId: "other", libraryEpoch: epoch, revision: "2", treeRevision: "1",
          } }
        : { type: "folder.delete", id: folder.id });
      await expect(action).rejects.toThrow("权限已变化");
      expect(confirming).toHaveBeenCalledTimes(1);
      expect(writes).toEqual([]);
    } finally {
      dispose();
    }
  },
);

it("previews actual note and folder counts, aborts on cancel and submits only the reviewed token", async () => {
  const base = fetch;
  const log: string[] = [];
  const confirm = vi.fn(() => false);
  vi.stubGlobal("confirm", confirm);
  vi.stubGlobal("fetch", async (url: string, options: RequestInit) => {
    const path = new URL(url, "http://localhost").pathname.replace(
      "/api/v1",
      "",
    );
    const body = options.body ? JSON.parse(String(options.body)) : undefined;
    if (path === "/folders/root-a/children")
      return Response.json({
        data: {
          items: [
            { id: "dir", name: "目录", parent_id: "root-a", revision: "2" },
          ],
        },
      });
    if (path === "/recycle-previews") {
      log.push("preview:" + body.target_id);
      return Response.json({
        data: {
          expected_revision: body.target_type === "note" ? "1" : "2",
          preview_token: "reviewed-" + body.target_id,
          notes: 1,
          folders: body.target_type === "note" ? 0 : 1,
          assets: 0,
          tasks: 1,
          backlinks: 0,
          rules: 0,
          previously_trashed: 1,
          previously_trashed_folders: 0,
        },
      });
    }
    if (path.endsWith("/trash")) {
      log.push(path + ":" + body.preview_token + ":" + body.expected_revision);
      return Response.json({ data: {} });
    }
    return base(url, options);
  });
  await server.loadServer();
  await expect(
    server.executeServer({ type: "note.delete", id: note.id }),
  ).rejects.toThrow("取消");
  expect(log).toEqual(["preview:note-a"]);
  confirm.mockReturnValue(true);
  await server.executeServer({ type: "note.delete", id: note.id });
  await server.executeServer({ type: "folder.delete", id: "dir" });
  expect(confirm).toHaveBeenLastCalledWith(
    expect.stringContaining("不含此前回收的 1 篇"),
  );
  expect(log).toEqual([
    "preview:note-a",
    "preview:note-a",
    "/notes/note-a/trash:reviewed-note-a:1",
    "preview:dir",
    "/folders/dir/trash:reviewed-dir:2",
  ]);
});

it("moves a note without related objects to the trash without asking, and marks a cancel as cancelled", async () => {
  const { isCancelled } = await import("../src/lib/confirm");
  const base = fetch;
  const log: string[] = [];
  const confirm = vi.fn(() => false);
  vi.stubGlobal("confirm", confirm);
  let tasks = 0;
  vi.stubGlobal("fetch", async (url: string, options: RequestInit) => {
    const path = new URL(url, "http://localhost").pathname.replace(
      "/api/v1",
      "",
    );
    const body = options.body ? JSON.parse(String(options.body)) : undefined;
    if (path === "/recycle-previews")
      return Response.json({
        data: {
          expected_revision: "1",
          preview_token: "reviewed",
          notes: 1,
          folders: 0,
          assets: 0,
          tasks,
          backlinks: 0,
          rules: 0,
          previously_trashed: 0,
          previously_trashed_folders: 0,
        },
      });
    if (path.endsWith("/trash")) {
      log.push(path + ":" + body.preview_token);
      return Response.json({ data: {} });
    }
    return base(url, options);
  });
  await server.loadServer();
  tasks = 2;
  const refused = await server
    .executeServer({ type: "note.delete", id: note.id })
    .catch((e) => e);
  expect(isCancelled(refused)).toBe(true);
  expect(confirm).toHaveBeenLastCalledWith(
    expect.stringContaining("涉及 2 条任务关联"),
  );
  expect(log).toEqual([]);
  tasks = 0;
  confirm.mockClear();
  await server.executeServer({ type: "note.delete", id: note.id });
  expect(confirm).not.toHaveBeenCalled();
  expect(log).toEqual(["/notes/note-a/trash:reviewed"]);
});

it("distinguishes section codes from root folder IDs using the current bootstrap", async () => {
  const boot = await server.connect();
  const requests: URLSearchParams[] = [];
  vi.mocked(fetch).mockImplementation(async (input) => {
    requests.push(new URL(String(input), "http://localhost").searchParams);
    return Response.json({ data: { items: [] } });
  });
  const search = (scope: string) =>
    server.searchServer("x", scope, "", false, "time", new AbortController().signal);
  await search("inbox");
  await search("root-a");
  server.restoreSession({
    ...boot,
    sections: [{ id: "section-b", code: "inbox", root_folder_id: "root-b" }],
  });
  await search("inbox");
  expect(requests.map((q) => [
    q.get("scope_kind"), q.get("section_id"), q.get("folder_id"),
  ])).toEqual([
    ["section", "section-a", null],
    ["folder", null, "root-a"],
    ["section", "section-b", null],
  ]);
});

it("freezes an all-match selection in its section with the favorite filter", async () => {
  const base = fetch;
  let request: any;
  vi.stubGlobal("fetch", async (url: string, opts: RequestInit) => {
    if (url.endsWith("/batch-preview")) {
      request = JSON.parse(String(opts.body));
      return Response.json({
        data: { batch_id: "selected", revisions: { n: "7" } },
      });
    }
    return base(url, opts);
  });
  const frozen = await server.selectNotes("inbox", "favorites", "", false);
  expect(frozen.revisions).toEqual({ n: "7" });
  expect(request).toMatchObject({
    library_id: "lib",
    library_epoch: epoch,
    action: "select",
    matching: { section_id: "section-a", favorite: true, archived: false },
  });
  expect(request.matching).not.toHaveProperty("folder_id");
  expect(() => server.selectNotes("inbox", "root", "missing", false)).toThrow();
});

it("does not replace a newer display with a delayed flag refresh or clear the local body", async () => {
  const original = (await server.loadServer()).notes[0];
  const { persist } = await import("../src/data/edit-session");
  const session = openEditor(original);
  await persist(session, { title: "B", body: "local" });
  const base = fetch;
  let started!: () => void, finish!: () => void;
  const waiting = new Promise<void>((r) => (started = r));
  const delay = new Promise<void>((r) => (finish = r));
  let first = true;
  vi.stubGlobal("fetch", async (url: string, options: RequestInit) => {
    if (url.endsWith("/pin")) {
      note.revision = "2";
      note.is_pinned = true;
      return Response.json({ data: { id: note.id, library_epoch: epoch } });
    }
    if (first && url.includes("sync/note-bundles")) {
      first = false;
      const snapshot = await base(url, options);
      started();
      await delay;
      return snapshot;
    }
    return base(url, options);
  });
  const late = server.executeServer({
    type: "note.meta",
    original,
    id: note.id,
    patch: { pinned: true },
  });
  await waiting;
  note.revision = "3";
  note.is_pinned = false;
  note.markdown = "remote C";
  await server.ensureServerNote(note.id, true);
  finish();
  expect((await late).notes[0]).toMatchObject({
    revision: "3",
    pinned: false,
    body: "remote C",
  });
  expect((await server.listDrafts())[0]).toMatchObject({
    body: "local",
    origin: { edit_token: "t1" },
    seq: 1,
  });
});

it("does not renew an old upload's identity from bootstrap", async () => {
  const { anchor } = await import("../src/data/upload-anchor");
  const file = new File(["a"], "a.png", { type: "image/png" });
  const slot = anchor(file, epoch, note.id, "writer", 0, {
    library_id: "other",
    authorization_version: "1",
  });
  await expect(
    server.uploadServer(note.id, file, epoch, { slot }),
  ).rejects.toThrow();
  expect(calls.some((c) => c.path.startsWith("/uploads"))).toBe(false);
});

it("blocks navigation after another tab cancels an unsent save, until a new input is confirmed", async () => {
  const { persist, localInput, cancelledInput, requireReceipt } = await import(
    "../src/data/edit-session"
  );
  const { local } = await import("../src/data/note-cache");
  const { execute, demoMode } = await import("../src/data/repository");
  const { inputGuard, registerLeaveGuard, prepareLeave, checkNavigation } =
    await import("../src/data/pending-editor");
  const session = openEditor((await server.loadServer()).notes[0]);
  const db = await local;
  let input = { title: "标题", body: "A" },
    dirty = true,
    seq = 1;
  await persist(session, input);
  const durable = Promise.resolve(true);
  const state = () => ({
    session,
    seq,
    dirty,
    composing: false,
    conflict: false,
    durable,
    verifyLocal: () => localInput(session, input),
  });
  const guard = inputGuard(state, async () => {
    try {
      await (demoMode ? server.executeServer : execute)({
        type: "note.content",
        id: note.id,
        session,
        ...input,
        manual: false,
      });
      dirty = false;
    } catch {}
  });
  const cleanup = registerLeaveGuard(note.id, guard);
  const instance = {},
    read = () => ({
      instance,
      seq,
      target: "home",
      noteId: note.id,
      composing: false,
    });
  const blocker = { proceed: vi.fn(), reset: vi.fn() };
  const navigate = () =>
    checkNavigation(
      read,
      blocker,
      async () => {},
      (e) => {
        throw e;
      },
    );
  const requests = () => calls.filter((c) => c.path.endsWith("/content"));
  try {
    const original = fetch;
    let resume!: () => void, entered!: () => void;
    const paused = new Promise<void>((r) => (entered = r)),
      wait = new Promise<void>((r) => (resume = r));
    vi.stubGlobal("fetch", async (url: string, options: RequestInit) => {
      if (url.includes("/bootstrap")) {
        entered();
        await wait;
      }
      return original(url, options);
    });
    const waiting = navigate();
    await paused;
    const [op] = await db.getAll("outbox");
    expect(op.sent).toBe(false);
    expect(op.body.client_seq).toBe("2");
    expect(await localInput(session, input)).toBe(true);
    vi.resetModules();
    const other = await import("../src/data/edit-session");
    await other.discardDraft(session.key, 2);
    resume();
    await waiting;
    expect(await cancelledInput(session)).toBe(true);
    expect((await db.get("state", session.key)).accepted).toBeUndefined();
    expect(await localInput(session, input)).toBe(false);
    expect(dirty).toBe(true);
    expect(blocker.reset).toHaveBeenCalledOnce();
    expect(blocker.proceed).not.toHaveBeenCalled();
    expect(await prepareLeave("navigate")).toEqual([
      { noteId: note.id, status: "needs-action" },
    ]);
    expect(await server.pending()).toBe(0);
    expect(requests()).toHaveLength(0);
    seq++;
    input = { ...input, body: "B" };
    await persist(session, input);
    await navigate();
    expect(blocker.proceed).toHaveBeenCalledOnce();
    expect(dirty).toBe(false);
    expect(requests()).toHaveLength(1);
    const body = requests()[0].body;
    expect(body.client_seq).toBe("5");
    expect(await prepareLeave("navigate")).toEqual([
      { noteId: note.id, status: "confirmed" },
    ]);
    await requireReceipt(session, body.operation_id, 5);
    for (const field of [
      "library_id",
      "library_epoch",
      "writer_id",
      "note_id",
      "operation_id",
      "accepted_client_seq",
    ]) {
      const head = await db.get("state", session.key);
      await db.put(
        "state",
        { ...head, receipt: { ...head.receipt, [field]: "wrong" } },
        session.key,
      );
      await expect(
        requireReceipt(session, body.operation_id, 5),
      ).rejects.toThrow("匹配回执");
      await db.put("state", head, session.key);
    }
  } finally {
    cleanup();
  }
});

it("keeps the exact local draft for an unknown sent request and forbids cancellation", async () => {
  const { persist, localInput, discardDraft } = await import(
    "../src/data/edit-session"
  );
  const { local } = await import("../src/data/note-cache");
  const { inputGuard } = await import("../src/data/pending-editor");
  const session = openEditor((await server.loadServer()).notes[0]);
  const input = { title: "标题", body: "A" };
  await persist(session, input);
  const original = fetch;
  let requests = 0;
  vi.stubGlobal("fetch", async (url: string, options: RequestInit) => {
    if (url.includes("/content")) {
      requests++;
      throw Error("lost");
    }
    return original(url, options);
  });
  const guard = inputGuard(
    () => ({
      session,
      dirty: true,
      seq: 1,
      composing: false,
      conflict: false,
      durable: written,
      verifyLocal: () => localInput(session, input),
    }),
    async () => {
      await expect(
        server.executeServer({
          type: "note.content",
          id: note.id,
          session,
          ...input,
          manual: false,
        }),
      ).rejects.toThrow();
    },
  );
  const written = Promise.resolve(true);
  expect(await guard("navigate")).toBe("local");
  expect(requests).toBe(2);
  expect(
    (await (await local).get("state", session.key)).accepted,
  ).toBeUndefined();
  await expect(discardDraft(session.key, 2)).rejects.toThrow("未决请求");
  expect(await localInput(session, input)).toBe(true);
});

it("keeps unsaved input when draft and outbox writes fail", async () => {
  const { persist } = await import("../src/data/edit-session");
  const { inputGuard } = await import("../src/data/pending-editor");
  const session = openEditor((await server.loadServer()).notes[0]);
  const input = { title: "标题", body: "A" };
  const { local } = await import("../src/data/note-cache");
  const db = await local;
  const write = vi
    .spyOn(IDBDatabase.prototype, "transaction")
    .mockImplementation(() => {
      throw Error("quota");
    });
  try {
    const durable = persist(session, input).then(
      () => true,
      () => false,
    );
    const guard = inputGuard(
      () => ({
        session,
        dirty: true,
        seq: 1,
        composing: false,
        conflict: false,
        durable,
      }),
      async () => {
        await expect(
          server.executeServer({
            type: "note.content",
            id: note.id,
            session,
            ...input,
            manual: false,
          }),
        ).rejects.toThrow("quota");
      },
    );
    expect(await guard("navigate")).toBe("needs-action");
  } finally {
    write.mockRestore();
  }
  expect(await db.get("state", session.key)).toBeUndefined();
  expect(await db.get("drafts", session.key)).toBeUndefined();
  expect(calls.filter((c) => c.path.endsWith("/content"))).toHaveLength(0);
});

function mockLazyPage(items: (params: URLSearchParams) => unknown[]) {
  const origin = { library_epoch: epoch, library_id: "lib", tree_revision: "1" };
  const base = fetch;
  vi.stubGlobal("fetch", async (url: string, options: RequestInit) => {
    const { pathname: path, searchParams } = new URL(url, "http://localhost");
    if (path.endsWith("/bootstrap")) {
      const { data } = await (await base(url, options)).json();
      data.capabilities.lazy_notes = true;
      return Response.json({ data });
    }
    if (path.endsWith("/sync/catalog"))
      return Response.json({ data: { ...origin, tags: [], assets: [], folders: [] } });
    if (path.endsWith("/notes"))
      return Response.json({ data: { ...origin, items: items(searchParams) } });
    return base(url, options);
  });
}

it("retains complete matching bodies and ordered associations when refreshing a lazy page", async () => {
  const previous = await server.loadServer();
  const sample = previous.notes[0];
  const ids = ["a", "b", "changed", "unloaded", "otherEpoch"];
  previous.notes = ids.map((id) => ({
    ...sample,
    id,
    libraryEpoch: id === "otherEpoch" ? "old" : epoch,
    body: "正文" + id,
    contentHash: "hash" + id,
    bodyLoaded: id !== "unloaded",
  }));
  const owners = ["b", "a", "otherEpoch", "b", "unloaded", "a", "changed"];
  let versionReads = 0, assetReads = 0;
  previous.versions = owners.map((noteId, i) => ({
    get noteId() { versionReads++; return noteId; },
    id: "v" + i, title: "旧标题", body: "版本" + i, createdAt: note.created_at,
  }));
  previous.assets = owners.map((noteId, i) => ({
    get noteId() { assetReads++; return noteId; },
    id: "f" + i, name: "附件" + i, size: 5, type: "text/plain", createdAt: note.created_at,
  }));
  mockLazyPage(() => ids.map((id) => ({
    ...note, id, content_hash: "hash" + id, revision: id === "changed" ? "2" : "1",
  })));
  calls.length = 0;
  const next = await server.loadServer();
  expect(next.notes.map((n) => n.body)).toEqual(["正文a", "正文b", "", "", ""]);
  expect(versionReads).toBe(owners.length);
  // The four retained attachments are also serialized into the catalog cache.
  expect(assetReads).toBe(owners.length + 4);
  expect(next.versions.map((v) => v.id)).toEqual(["v1", "v5", "v0", "v3"]);
  expect(next.assets.map((a) => a.id)).toEqual(["f1", "f5", "f0", "f3"]);
  expect(calls.some((c) => c.path.endsWith("/note-bundles"))).toBe(false);
});

it("rechecks published attachments after waiting for an offline pin", async () => {
  const cache = await import("../src/data/note-cache");
  const db = await cache.local;
  const initial = await server.loadServer();
  const ids = ["first", note.id, "last"];
  const notes = ids.map((id) => ({ ...initial.notes[0], id }));
  const files = ["first", "last"].map((noteId) => ({
    id: noteId, noteId, name: "初始", size: 1, type: "text/plain", createdAt: note.created_at,
  }));
  const snapshot = { ...initial, notes, assets: files };
  server.publish(snapshot);
  await db.put("state", [{ section: "inbox", folderId: null }], "offline_pins");
  const pinBundle = cache.pinBundle;
  const pinned = vi.spyOn(cache, "pinBundle").mockImplementation(async (...args) => {
    const body = await pinBundle(...args);
    server.publish({ ...snapshot, assets: files.map((f) => ({ ...f, name: "更新" })) });
    return body;
  });
  mockLazyPage((params) =>
    (params.has("section_id") ? [note.id] : ids).map((id) => ({ ...note, id, content_hash: "h1" })),
  );
  try {
    const next = await server.loadServer();
    expect(pinned).toHaveBeenCalledTimes(1);
    expect(next.assets.map((a) => [a.noteId, a.name])).toEqual([
      ["first", "初始"], ["last", "更新"],
    ]);
  } finally {
    pinned.mockRestore();
  }
});

it("resolves the first exact tag once until a new catalog replaces it", async () => {
  const listing = await import("../src/data/listing");
  const first = { name: "T", id: "first", revision: "1" };
  const next = { ...first, id: "next", revision: "2" };
  const ids: string[] = [];
  let scans = 0;
  const lower = {
    ...first,
    id: "lower",
    get name() {
      scans++;
      return "t";
    },
  };
  const publish = (...tags: (typeof first)[]) =>
    listing.publish(
      { ...listing.state, listingGeneration: 1 },
      { folders: new Map(), tags },
    );
  const original = fetch;
  vi.stubGlobal("fetch", async (url: string, options: RequestInit) => {
    const u = new URL(url, "http://localhost");
    if (u.pathname.endsWith("/bootstrap")) return original(url, options);
    ids.push(
      u.searchParams.get("tag_id") ||
        u.searchParams.get("tag_ids") ||
        JSON.parse(String(options.body)).matching.tag_id,
    );
    return Response.json({
      data: {
        items: [],
        library_id: "lib",
        library_epoch: epoch,
        tree_revision: "1",
      },
    });
  });
  const search = () =>
    server.searchServer(
      "a",
      "all",
      "T",
      false,
      "time",
      new AbortController().signal,
    );
  const page = () =>
    server.readNotePage({
      folderId: "root",
      tag: "T",
      sort: "time",
      archived: false,
    });
  const match = () => server.selectNotes(undefined, "root", "T", false);
  publish(lower, first, next);
  await search();
  listing.publish(listing.state);
  await page();
  await match();
  expect(scans).toBe(1);
  expect(listing.requireTag("T", "标签已变化，请刷新")).toBe(first);
  publish(next);
  await match();
  expect(listing.tagNamed("T")).toBe(next);
  expect(ids).toEqual(["first", "first", "first", "next"]);
  publish();
  expect(listing.tagNamed("T")).toBeUndefined();
  await expect(search()).rejects.toThrow("所选标签已变化，请重新选择");
  await expect(page()).rejects.toThrow("标签已变化，请重新选择");
  expect(match).toThrow("所选范围已变化，请重新选择");
  expect(ids).toHaveLength(4);
});

it("reads one scoped page and only requested branches without pruning unloaded bodies", async () => {
  const { local } = await import("../src/data/note-cache");
  const db = await local;
  await db.put("bodies", { note: { id: "other" } }, "epoch-a:other");
  await db.put("state", { other: { revision: "1" } }, "body_index:epoch-a");
  const origin = {
    library_epoch: epoch,
    library_id: "lib",
    tree_revision: "1",
  };
  const requests: URL[] = [];
  const original = fetch;
  vi.stubGlobal("fetch", async (url: string, options: RequestInit) => {
    const u = new URL(url, "http://localhost");
    requests.push(u);
    if (u.pathname.endsWith("/bootstrap")) {
      const { data } = await (await original(url, options)).json();
      data.capabilities.lazy_notes = true;
      return Response.json({ data });
    }
    if (u.pathname.endsWith("/sync/catalog")) {
      const path = u.searchParams.get("path_id");
      return Response.json({
        data: {
          ...origin,
          tags: [{ name: "T", id: "tag-a" }],
          assets: [],
          opened: path ? [path] : [],
          folders: path
            ? [
                {
                  id: "f",
                  name: "子目录",
                  parent_id: "root-a",
                  section_id: "section-a",
                  revision: "1",
                },
              ]
            : [],
        },
      });
    }
    if (u.pathname.endsWith("/notes"))
      return Response.json({
        data: {
          ...origin,
          next_cursor: u.searchParams.has("cursor") ? null : "next",
          items: [
            {
              ...note,
              id: u.searchParams.has("cursor") ? note.id : "n1",
              markdown: undefined,
            },
          ],
        },
      });
    return original(url, options);
  });
  const first = await server.loadServer();
  const lists = () => requests.filter((u) => u.pathname.endsWith("/notes"));
  expect(lists()).toHaveLength(1);
  expect(lists()[0].searchParams.get("limit")).toBe("30");
  expect(first.folders).toEqual([]);
  expect(await db.get("bodies", "epoch-a:other")).toBeTruthy();
  expect((await server.openBranch("f")).folders[0].id).toBe("f");
  await server.openBranch("f");
  expect(requests.filter((u) => u.searchParams.has("path_id"))).toHaveLength(1);
  const filter = {
    section: "inbox" as const,
    folderId: "favorites",
    tag: "T",
    sort: "title",
    archived: false,
  };
  const page = await server.readNotePage(filter);
  expect(page.ids).toEqual(["n1"]);
  expect(Object.fromEntries(lists()[1].searchParams)).toMatchObject({
    section_id: "section-a",
    tag_id: "tag-a",
    sort: "title",
    favorite: "true",
  });
  const next = await server.readNotePage(filter, page.cursor!);
  expect(next.ids).toEqual([note.id]);
  expect(next.cursor).toBeNull();
  expect(next.data.notes[0].bodyLoaded).toBe(false);
  const opened = await server.ensureServerNote(note.id);
  expect(opened.notes.find((n) => n.id === note.id)?.body).toBe(note.markdown);
  expect(opened.listingGeneration).toBe(next.data.listingGeneration);
  note.revision = "2";
  const updated = await server.ensureServerNote(note.id, true);
  expect(updated.listingGeneration).not.toBe(next.data.listingGeneration);
  await server.readNotePage(filter, undefined, 60);
  expect(lists().at(-1)?.searchParams.get("limit")).toBe("60");
  await server.readNotePage(filter, undefined, 120);
  expect(lists().at(-1)?.searchParams.get("limit")).toBe("100");
  await expect(
    server.readNotePage({ ...filter, tag: "missing" }),
  ).rejects.toThrow("标签已变化");
  origin.tree_revision = "2";
  await expect(server.readNotePage(filter)).rejects.toThrow("目录或知识库");
});

it("previews only this device's owner guard, keeps cancelled holds and rescans after confirmation", async () => {
  const row = (await server.loadServer()).notes[0],
    session = openEditor(row);
  const original = fetch,
    actions: any[] = [];
  vi.stubGlobal("fetch", async (url: string, options: RequestInit) => {
    if (!url.endsWith("/draft-assets")) return original(url, options);
    const body = JSON.parse(String(options.body));
    actions.push(body);
    if (body.action === "hold")
      return Response.json({ data: { protected: 1 } });
    return Response.json({
      data: {
        preview_token: "token",
        files: [
          {
            id: "f",
            name: "offline.txt",
            bytes: 5,
            sha256: "hash",
            protected: ["draft", "unknown"],
          },
        ],
      },
    });
  });
  await server.protectAssets(note.id, session);
  expect(actions[0]).toMatchObject({
    library_id: "lib",
    library_epoch: epoch,
    expected_revision: "1",
    writer_id: session.writer,
    action: "hold",
  });
  expect(await server.reviewDeviceAssets(row, () => false)).toEqual([]);
  expect(actions.map((a) => a.action)).toEqual(["hold", "preview_release"]);
  const result = await server.reviewDeviceAssets(
    row,
    (message) => message.includes("offline.txt") && message.includes("hash"),
  );
  expect(result).toEqual(["f · draft、unknown"]);
  expect(actions[3]).toMatchObject({
    action: "release",
    preview_token: "token",
    device_id: actions[0].device_id,
    writer_id: session.writer,
  });
  expect(await server.reviewDeviceAssets(row, () => true)).toEqual([]);
  expect(actions).toHaveLength(4);
});

it("atomically commits B when a late A+B sync races an equal or newer A and survives reload", async () => {
  const base = fetch;
  const { local, cachedBody } = await import("../src/data/note-cache");
  const { persist } = await import("../src/data/edit-session");
  const db = await local;
  let revision = 1,
    currentA = 1,
    pause = false,
    missing = false;
  const b = "note-b";
  const bundle = (id: string, r: number) => ({
    ...note,
    id,
    revision: String(r),
    markdown: id + "-" + r,
    library_id: "lib",
    library_epoch: epoch,
    authorization_version: "1",
    edit_token: "proof" + r,
    content_hash: "hash" + r,
  });
  let enter!: () => void, resume!: () => void;
  const waiting = new Promise<void>((r) => (enter = r)),
    release = new Promise<void>((r) => (resume = r));
  vi.stubGlobal("fetch", async (url: string, options: RequestInit) => {
    const u = new URL(url, "http://localhost"),
      p = u.searchParams;
    if (u.pathname.endsWith("note-bundles")) {
      const ids = p.get("note_ids")!.split(",");
      const notes = ids
        .filter((id) => !missing || id !== b)
        .map((id) => bundle(id, id === b ? revision : currentA));
      if (pause && ids.length === 2) {
        enter();
        await release;
      }
      return Response.json({ data: { notes, versions: [], assets: [] } });
    }
    if (u.pathname.endsWith("/notes"))
      return Response.json({
        data: { items: [bundle(note.id, currentA), bundle(b, revision)] },
      });
    if (u.pathname.endsWith("/changes")) {
      const cursor = "v" + revision;
      return Response.json({
        data: {
          items:
            p.get("cursor") === cursor
              ? []
              : [note.id, b].map((entity_id) => ({
                  entity_id,
                  entity_type: "note",
                })),
          next_cursor: cursor,
          window_token: "window",
          has_more: false,
        },
      });
    }
    if (u.pathname.endsWith("/entities"))
      return Response.json({
        data: {
          items: [{ id: b, state: "active", revision: String(revision) }],
        },
      });
    return base(url, options);
  });
  const original = (await server.synchronize()).data!;
  const editor = openEditor(original.notes.find((n) => n.id === b)!);
  await persist(editor, { title: "local", body: "draft" });
  revision = currentA = 2;
  pause = true;
  const syncing = server.synchronize();
  await waiting;
  await server.ensureServerNote(note.id, true);
  resume();
  const merged = (await syncing).data!;
  expect(merged.notes.map((n) => n.revision)).toEqual(["2", "2"]);
  expect((await cachedBody(epoch, b))?.note.revision).toBe("2");
  expect((await db.get("state", "sync_cursor")).cursor).toBe("v2");
  expect(
    (await server.synchronize()).data?.notes.find((n) => n.id === b)?.revision,
  ).toBe("2");
  vi.resetModules();
  server = await loadClient();
  const reloaded = await server.synchronize();
  expect(reloaded.data?.notes.find((n) => n.id === b)?.body).toBe("note-b-2");
  revision = 3;
  currentA = 4;
  missing = true;
  await expect(server.synchronize()).rejects.toThrow("尚未取回");
  expect((await db.get("state", "sync_cursor")).cursor).toBe("v2");
  missing = false;
  const originalPut = IDBObjectStore.prototype.put;
  const broken = vi
    .spyOn(IDBObjectStore.prototype, "put")
    .mockImplementation(function (this: IDBObjectStore, value, key) {
      if (key === "sync_cursor") throw Error("quota");
      return originalPut.call(this, value, key);
    });
  try {
    await expect(server.synchronize()).rejects.toThrow("quota");
  } finally {
    broken.mockRestore();
  }
  expect((await db.get("state", "sync_cursor")).cursor).toBe("v2");
  expect((await cachedBody(epoch, b))?.note.revision).toBe("2");
  expect(
    (await db.get("state", "cache")).data.notes.find((n: any) => n.id === b)
      .revision,
  ).toBe("2");
  const retry = (await server.synchronize()).data!;
  expect(retry.notes.find((n) => n.id === b)?.revision).toBe("3");
  expect((await cachedBody(epoch, b))?.note.revision).toBe("3");
  expect((await db.get("state", "sync_cursor")).cursor).toBe("v3");
  expect(await db.get("drafts", editor.key)).toMatchObject({
    body: "draft",
    seq: 1,
  });
});

it.each(["new", "trash"])(
  "does not dispatch a command under an epoch adopted during editor flush (%s)",
  async (kind) => {
    const data = await server.loadServer();
    const execute = vi.fn(async () => data);
    const loadLibrary = vi.fn(async () => data);
    const fresh = { ...data, notes: [] };
    let finish!: () => void;
    const pending = new Promise<void>((resolve) => { finish = resolve; });
    let reloading!: Promise<void>;
    vi.doMock("../src/data/repository", async (load) => ({
      ...(await load<typeof import("../src/data/repository")>()),
      demoMode: true, loadLibrary, execute,
    }));
    const React = await import("react");
    const { LibraryProvider, useLibrary } = await import("../src/data/context");
    const { registerPendingEditor } = await import("../src/data/pending-editor");
    const { componentHost } = await import("./react-host");
    const { root } = componentHost();
    let latest!: ReturnType<typeof useLibrary>;
    function Observe() {
      latest = useLibrary();
      return null;
    }
    const remove = registerPendingEditor(note.id, async () => {
      epoch = "epoch-b";
      await server.connect();
      reloading = latest.reload();
    });
    try {
      root.render(React.createElement(LibraryProvider, {
        children: React.createElement(Observe),
      }));
      await vi.waitFor(() => expect(latest.data).toBe(data));
      loadLibrary.mockImplementationOnce(async () => {
        await pending;
        return fresh;
      });
      const command = kind === "new"
        ? { type: "note.create" as const, note: { ...data.notes[0], id: "local" } }
        : { type: "note.delete" as const, id: note.id };
      await expect(latest.run(command)).rejects.toThrow("权限已变化");
      expect(execute).not.toHaveBeenCalled();
      finish();
      await reloading;
      await vi.waitFor(() => expect(latest.data).toBe(fresh));
      expect(latest.loading).toBe(false);
      remove();
      epoch = "epoch-a";
      await server.connect();
      await latest.reload();
      await latest.run(command);
      expect(execute).toHaveBeenCalledTimes(1);
    } finally {
      remove();
      root.unmount();
      vi.doUnmock("../src/data/repository");
      vi.unstubAllGlobals();
    }
  },
);

it.each(["same", "late", "advanced"])(
  "mounts the LibraryProvider focus callback for competing refreshes (%s)",
  async (mode) => {
    const base = fetch;
    const { local } = await import("../src/data/note-cache");
    const db = await local;
    const React = await import("react");
    const { componentHost } = await import("./react-host");
    const { demoMode } = await import("../src/data/repository");
    if (demoMode)
      vi.doMock("../src/data/repository", async (importOriginal) => ({
        ...(await importOriginal<typeof import("../src/data/repository")>()),
        demoMode: false,
        loadLibrary: server.loadServer,
      }));
    const { LibraryProvider, useLibrary } = await import("../src/data/context");
    const { root, eventWindow } = componentHost();
    const b = "note-b";
    let r = 1,
      a = 1,
      entered!: () => void,
      resume!: () => void;
    const started = new Promise<void>((f) => (entered = f)),
      pause = new Promise<void>((f) => (resume = f));
    const bundle = (id: string) => ({
      ...note,
      id,
      revision: String(id === b ? r : a),
      markdown: id + (id === b ? r : a),
      library_id: "lib",
      library_epoch: epoch,
      authorization_version: "1",
      edit_token: "proof" + r,
      content_hash: "hash" + r,
    });
    vi.stubGlobal("fetch", async (url: string, options: RequestInit) => {
      const u = new URL(url, "http://localhost"),
        params = u.searchParams;
      if (u.pathname.endsWith("/notes"))
        return Response.json({ data: { items: [bundle(note.id), bundle(b)] } });
      if (u.pathname.endsWith("/note-bundles")) {
        const notes = params.get("note_ids")!.split(",").map(bundle);
        if (notes.length === 2 && r === 2 && mode !== "advanced") {
          entered();
          await pause;
        }
        return Response.json({ data: { notes, versions: [], assets: [] } });
      }
      if (u.pathname.endsWith("/changes")) {
        const cursor = "p" + r;
        return Response.json({
          data: {
            items:
              params.get("cursor") === cursor
                ? []
                : [note.id, b].map((entity_id) => ({
                    entity_id,
                    entity_type: "note",
                  })),
            next_cursor: cursor,
            window_token: "window",
            has_more: false,
          },
        });
      }
      return base(url, options);
    });
    let latest: ReturnType<typeof useLibrary>;
    function Observe() {
      latest = useLibrary();
      return null;
    }
    try {
      root.render(
        React.createElement(LibraryProvider, {
          children: React.createElement(Observe),
        }),
      );
      await vi.waitFor(async () =>
        expect((await db.get("state", "sync_cursor"))?.cursor).toBe("p1"),
      );
      vi.resetModules();
      const second = await loadClient();
      await second.loadServer();
      if (mode === "advanced") {
        r = a = 3;
        await second.synchronize();
        eventWindow.dispatchEvent(new Event("focus"));
      } else {
        r = a = 2;
        eventWindow.dispatchEvent(new Event("focus"));
        await started;
        a = 3;
        if (mode === "same")
          latest!.replace(await server.ensureServerNote(note.id, true));
        else {
          r = 3;
          await second.synchronize();
        }
        resume();
      }
      await vi.waitFor(() =>
        expect(latest!.data!.notes.map((n) => [n.id, n.revision])).toEqual([
          [note.id, "3"],
          [b, String(r)],
        ]),
      );
      expect((await db.get("state", "sync_cursor")).cursor).toBe("p" + r);
      expect((await db.get("bodies", epoch + ":" + b)).note.revision).toBe(
        String(r),
      );
    } finally {
      resume();
      root.unmount();
      vi.doUnmock("../src/data/repository");
      vi.unstubAllGlobals();
    }
  },
);

it("repins the exact revision even if a pin-only change preserves the content hash", async () => {
  const base = fetch;
  const { local, cachedBody } = await import("../src/data/note-cache");
  const db = await local;
  const origin = {
    library_id: "lib",
    library_epoch: epoch,
    tree_revision: "1",
  };
  let bundles = 0,
    missing = false;
  vi.stubGlobal("fetch", async (url: string, options: RequestInit) => {
    const path = new URL(url, "http://localhost").pathname;
    const row = {
      ...note,
      ...origin,
      section_id: "section-a",
      content_hash: "constant",
      authorization_version: "1",
      edit_token: "t" + note.revision,
    };
    if (path.endsWith("/bootstrap")) {
      const { data } = await (await base(url, options)).json();
      data.capabilities.lazy_notes = true;
      return Response.json({ data });
    }
    if (path.endsWith("/sync/catalog"))
      return Response.json({
        data: { ...origin, folders: [], assets: [], tags: [], opened: [] },
      });
    if (path.endsWith("/notes"))
      return Response.json({
        data: {
          ...origin,
          items: [{ ...row, markdown: undefined, edit_token: undefined }],
        },
      });
    if (path.endsWith("/note-bundles")) {
      bundles++;
      return Response.json({
        data: { notes: missing ? [] : [row], versions: [], assets: [] },
      });
    }
    return base(url, options);
  });
  await server.pinOfflineFolder("inbox", null);
  note.is_pinned = true;
  note.revision = "2";
  await server.pinOfflineFolder("inbox", null);
  expect((await cachedBody(epoch, note.id))?.note).toMatchObject({
    revision: "2",
    pinned: true,
    origin: { edit_token: "t2" },
  });
  await server.pinOfflineFolder("inbox", null);
  expect(bundles).toBe(2);
  const key = epoch + ":" + note.id;
  const pkg = await db.get("bodies", key);
  pkg.versions.push({ id: "v-b", noteId: "note-b" });
  await db.put("bodies", pkg, key);
  await server.pinOfflineFolder("inbox", null);
  expect(bundles).toBe(3);
  expect((await db.get("bodies", key)).versions).toEqual([]);
  await db.delete("bodies", key);
  missing = true;
  await expect(server.pinOfflineFolder("inbox", null)).rejects.toThrow(
    "未取回",
  );
  expect(await server.offlinePins()).toHaveLength(1);
});

it("reads moved bodies in first change order and rebuilds folder membership on the next page", async () => {
  const { data: current } = await server.synchronize();
  const base = fetch;
  let scans = 0;
  const publish = (extra: boolean) => {
    const row = current!.notes[0];
    const data = { ...current!, listingGeneration: 1, openedBranches: [""] };
    const at = (id: string, folderId: string) => ({ ...row, id, folderId });
    server.publish({
      ...data,
      notes: [
        at("outer", "a"), at("first", "c"), at("second", "b"),
        { ...at("header", "b"), bodyLoaded: false },
        at("new", extra ? "c" : "elsewhere"),
      ],
      folders: ["a", "b", "c"].map((id, i) => ({
        id, section: "work", name: id,
        get parentId() {
          scans++;
          return ["missing", "a", "b"][i];
        },
      })),
    });
  };
  publish(false);
  const move = (entity_id: string) => ({ entity_type: "folder", action: "scope_invalidated", entity_id });
  const requests: string[] = [];
  let pages = 0;
  vi.stubGlobal("fetch", async (url: string, options: RequestInit) => {
    const u = new URL(url, "http://localhost");
    if (u.pathname.endsWith("/changes")) {
      if (pages++) publish(true);
      const items = pages === 1
        ? [move("b"), { entity_type: "note", entity_id: "direct" }, move("missing"), move("c"), move("a")]
        : [move("b"), move("c")];
      return Response.json({ data: { items, next_cursor: "p" + pages, window_token: "w", has_more: pages < 2 } });
    }
    if (u.pathname.endsWith("/note-bundles")) {
      requests.push(u.searchParams.get("note_ids")!);
      throw Error("stop after collecting the window");
    }
    return base(url, options);
  });
  await expect(server.synchronize()).rejects.toThrow("stop after collecting the window");
  expect(requests).toEqual(["first,second,direct,outer,new"]);
  expect(scans).toBeLessThanOrEqual(6);
});

it("reads the moved child at its final revision from a folder window without a library reload", async () => {
  const base = fetch;
  const { local } = await import("../src/data/note-cache");
  const db = await local;
  const origin = {
    library_id: "lib",
    library_epoch: epoch,
    tree_revision: "1",
  };
  const requests: string[] = [];
  vi.stubGlobal("fetch", async (url: string, options: RequestInit) => {
    const u = new URL(url, "http://localhost"),
      path = u.pathname.split("/").at(-1)!;
    requests.push(path);
    if (path === "bootstrap") {
      const { data } = await (await base(url, options)).json();
      data.capabilities.lazy_notes = true;
      data.tree_revision = origin.tree_revision;
      data.sections.push({
        id: "study",
        code: "study",
        root_folder_id: "new-root",
      });
      return Response.json({ data });
    }
    if (path === "catalog")
      return Response.json({
        data: {
          ...origin,
          start_cursor: "start",
          folders: [],
          tags: [],
          assets: [],
          opened: [],
        },
      });
    if (path === "notes")
      return Response.json({ data: { ...origin, items: [] } });
    if (path === "changes")
      return Response.json({
        data: {
          items:
            u.searchParams.get("cursor") === "end"
              ? []
              : [
                  {
                    entity_type: "folder",
                    entity_id: "parent",
                    revision: "4",
                    action: "scope_invalidated",
                  },
                  { entity_type: "note", entity_id: note.id, revision: "4" },
                ],
          next_cursor: "end",
          has_more: false,
          window_token: "window",
        },
      });
    if (path === "note-bundles")
      return Response.json({
        data: {
          notes: [
            {
              ...note,
              ...origin,
              folder_id: "nested",
              section_id: "study",
              revision: "4",
              content_hash: "h4",
              edit_token: "t4",
              authorization_version: "1",
            },
          ],
          versions: [],
          assets: [],
        },
      });
    return base(url, options);
  });
  await server.loadServer();
  requests.length = 0;
  origin.tree_revision = "2";
  const result = await server.synchronize();
  expect(result.data?.notes[0]).toMatchObject({
    revision: "4",
    folderId: "nested",
    section: "study",
  });
  expect((await db.get("bodies", epoch + ":" + note.id)).note.revision).toBe(
    "4",
  );
  expect((await db.get("state", "sync_cursor")).cursor).toBe("end");
  expect(requests).toEqual([
    "bootstrap",
    "changes",
    "catalog",
    "note-bundles",
    "bootstrap",
  ]);
  requests.length = 0;
  await server.synchronize();
  expect(requests).toEqual(["bootstrap", "changes"]);
});

it.each(["committed", "unknown", "changed"])(
  "keeps an uncertain creation after a lost reconnect and reload (%s)",
  async (state) => {
    const previous = fetch;
    const requests: any[] = [];
    const original = (await server.loadServer()).notes[0];
    vi.stubGlobal("fetch", async (url: string, options: RequestInit) => {
      if (url === "/api/v1/notes" && options.method === "POST") {
        const body = JSON.parse(String(options.body));
        requests.push(body);
        if (requests.length === 1) {
          offline = true;
          throw new TypeError("lost");
        }
        return Response.json({ data: { ...body, id: note.id } });
      }
      if (url.includes("/operations/")) {
        requests.push(url);
        return Response.json({
          data: { state, result: { ...requests[0], id: note.id } },
        });
      }
      return previous(url, options);
    });
    await expect(server.createOnce(original)).rejects.toThrow();
    offline = false;
    if (state === "changed") epoch = "epoch-b";
    vi.resetModules();
    server = await loadClient();
    await server.loadServer();
    const again = { ...original, id: "again" };
    const duplicate = { ...original, id: "double" };
    const retry = server.createOnce(again);
    if (state === "changed") {
      await expect(retry).rejects.toThrow("隔离");
      expect(requests).toHaveLength(1);
      return;
    }
    await Promise.all([retry, server.createOnce(duplicate)]);
    expect(requests[1]).toBe(
      "/api/v1/operations/" +
        requests[0].operation_id +
        "?library_epoch=epoch-a",
    );
    expect(requests).toHaveLength(state === "committed" ? 2 : 3);
    if (state === "unknown") expect(requests[2]).toEqual(requests[0]);
    expect(server.resolveCreated(again)).toBe(note.id);
    expect(server.resolveCreated(duplicate)).toBe(note.id);
    await server.createOnce({ ...original, id: "new" });
    expect(requests.at(-1).operation_id).not.toBe(requests[0].operation_id);
  },
);

it.each(["late", "empty", "reverse", "single", "local"])(
  "keeps a page's applied window distinct from the shared cache (%s)",
  async (mode) => {
    const base = fetch,
      ids = [note.id, "note-b"];
    const { local } = await import("../src/data/note-cache");
    const { persist } = await import("../src/data/edit-session");
    const db = await local;
    let r = 1,
      pause = false,
      enter!: () => void,
      resume!: () => void;
    const entered = new Promise<void>((f) => (enter = f)),
      released = new Promise<void>((f) => (resume = f));
    const log: string[] = [];
    const row = (id: string) => ({
      ...note,
      id,
      revision: String(r),
      markdown: id + "-" + r,
      library_id: "lib",
      library_epoch: epoch,
      authorization_version: "1",
      edit_token: "t" + r,
      content_hash: "h" + r,
    });
    vi.stubGlobal("fetch", async (url: string, options: RequestInit) => {
      if (offline) throw new TypeError("offline");
      const u = new URL(url, "http://localhost"),
        params = u.searchParams;
      if (u.pathname.endsWith("/notes"))
        return Response.json({ data: { items: ids.map(row) } });
      if (u.pathname.endsWith("/changes")) {
        const cursor = "c" + r;
        log.push("changes " + params.get("cursor") + "->" + cursor);
        return Response.json({
          data: {
            items:
              params.get("cursor") === cursor
                ? []
                : ids.map((entity_id) => ({ entity_type: "note", entity_id })),
            next_cursor: cursor,
            window_token: "window",
            has_more: false,
          },
        });
      }
      if (u.pathname.endsWith("/note-bundles")) {
        const notes = params.get("note_ids")!.split(",").map(row);
        log.push("bundle " + notes.length + " r" + r);
        if (pause) {
          pause = false;
          enter();
          await released;
        }
        return Response.json({ data: { notes, assets: [], versions: [] } });
      }
      return base(url, options);
    });
    const original = (await server.synchronize()).data!;
    const editor = openEditor(original.notes.find((n) => n.id === ids[1])!);
    await persist(editor, { title: "local", body: "D" });
    const draft = await db.get("drafts", editor.key);
    vi.resetModules();
    const another = await loadClient();
    await another.loadServer();
    const [first, second] =
      mode === "reverse" ? [another, server] : [server, another];
    log.length = 0;
    r = 2;
    let old;
    if (mode === "local") {
      await second.ensureServerNote(ids[1], true);
      await first.ensureServerNote(ids[0], true);
      const cache = await db.get("state", "cache");
      expect(cache.data.notes.map((n: any) => n.revision)).toEqual(["2", "2"]);
      expect(cache.cursor).toBe("c1");
      expect(log).toEqual(["bundle 1 r2", "bundle 1 r2"]);
    } else if (mode !== "empty") {
      pause = true;
      old = (
        mode === "single"
          ? first.ensureServerNote(note.id, true)
          : first.synchronize().then((x) => x.data!)
      ).catch((e) => String(e));
      await entered;
      r = 3;
    }
    const versions = (x: typeof original | string) =>
      typeof x === "string"
        ? x
        : x.notes
            .map((n) => n.revision)
            .sort()
            .join("");
    const newer = versions((await second.synchronize()).data!);
    resume();
    const late = old ? versions(await old) : "-";
    const empty = versions((await first.synchronize()).data!);
    const again = versions((await first.synchronize()).data!);
    const forced = versions(await first.ensureServerNote(note.id, true));
    const snapshot = await db.get("state", "cache"),
      cursor = (await db.get("state", "sync_cursor")).cursor;
    const index = await db.get("state", "body_index:" + epoch);
    const disk = await Promise.all(
      ids.map(async (id) =>
        [
          snapshot.data.notes.find((n: any) => n.id === id).revision,
          index[id].revision,
          (await db.get("bodies", epoch + ":" + id)).note.revision,
        ].join(""),
      ),
    );
    offline = true;
    vi.resetModules();
    const reloaded = await loadClient();
    await reloaded.loadServer();
    const bodies = [];
    for (const id of ids)
      bodies.push(
        await reloaded
          .ensureServerNote(id)
          .then((data) => data.notes.find((n) => n.id === id)?.body)
          .catch(() => "unreadable"),
      );
    console.log(
      "shared",
      mode,
      JSON.stringify({
        newer,
        late,
        empty,
        again,
        forced,
        disk,
        cursor,
        bodies,
        log,
      }),
    );
    const expected = String(r).repeat(2);
    expect(newer).toBe(expected);
    if (old) expect(late).toBe(expected);
    expect(snapshot.cursor).toBe(cursor);
    expect([empty, again, forced]).toEqual([expected, expected, expected]);
    expect(cursor).toBe("c" + r);
    expect(disk).toEqual(ids.map(() => String(r).repeat(3)));
    expect(bodies).toEqual(ids.map((id) => id + "-" + r));
    expect(await db.get("drafts", editor.key)).toEqual(draft);
  },
);

it.each(["created", "received", "finalized"])(
  "cancels unfinished ordinary uploads but keeps linked attachments (%s)",
  async (state) => {
    const { anchor } = await import("../src/data/upload-anchor");
    const { checksum } = await import("../src/data/sha256");
    const { local } = await import("../src/data/note-cache");
    const db = await local;
    const editor = openEditor((await server.loadServer()).notes[0]);
    const file = new File(["text"], "草稿.txt", { type: "text/plain" });
    const slot = anchor(file, epoch, note.id, editor.writer, 0, editor.origin);
    slot.uploadId = "text-upload";
    slot.hash = await checksum(file);
    const key = "upload:" + slot.id;
    await db.put("state", slot, key);
    const original = fetch;
    const cancel = vi.fn(() => Response.json({ data: { state: "cancelled" } }));
    vi.stubGlobal("fetch", async (url: string, options: RequestInit) => {
      if (url.endsWith("/uploads/text-upload/cancel")) return cancel();
      if (url.includes("/uploads/text-upload?"))
        return Response.json({
          data: {
            state,
            note_id: note.id,
            received_bytes: file.size,
            sha256: slot.hash,
            asset_id: state === "finalized" ? "linked" : undefined,
          },
        });
      return original(url, options);
    });
    await server.resolveUploadSlot(
      slot,
      true,
      editor.writer,
      () => true,
      async () => true,
    );
    expect(cancel).toHaveBeenCalledTimes(state === "finalized" ? 0 : 1);
    expect(await db.get("state", key)).toBeUndefined();
  },
);

it.each([
  "cancel",
  "late",
  "insert",
  "unknown",
  "old",
  "epoch",
  "writer",
  "hash",
])(
  "serializes actual upload resolution and preserves unresolved holds (%s)",
  async (mode) => {
    const { anchor, marker, replaceAnchor } = await import(
      "../src/data/upload-anchor"
    );
    const { local } = await import("../src/data/note-cache");
    const db = await local;
    const editor = openEditor((await server.loadServer()).notes[0]);
    const file = new File(["image"], "same.png", { type: "image/png" });
    const slot = anchor(file, epoch, note.id, editor.writer, 0, editor.origin);
    if (mode === "old") delete slot.edit_token;
    const key = "upload:" + slot.id;
    await db.put("state", slot, key);
    let body = marker(slot.id);
    const base = fetch;
    const requests: any[] = [];
    let entered!: () => void, resume!: () => void;
    const started = new Promise<void>((f) => (entered = f)),
      hold = new Promise<void>((f) => (resume = f));
    let statusReads = 0;
    vi.stubGlobal("fetch", async (url: string, options: RequestInit) => {
      if (url.endsWith("/uploads")) {
        const create = JSON.parse(String(options.body));
        expect(create.operation_id).toBe(slot.id);
        expect(create.writer_id).toBe(
          mode === "old" ? undefined : slot.session,
        );
        return Response.json({ data: { upload_id: "upload" } });
      }
      if (url.includes("/uploads/upload?")) {
        statusReads++;
        return Response.json({
          data: {
            state: "finalized",
            note_id: note.id,
            received_bytes: 5,
            asset_id: "original",
            sha256: mode === "hash" && statusReads > 1 ? "bad" : slot.hash,
          },
        });
      }
      if (url.endsWith("/cancel")) {
        requests.push(JSON.parse(String(options.body)));
        if (mode === "late") {
          entered();
          await hold;
        }
        return Response.json({
          data: { state: "finalized", released: true, asset_id: "original" },
        });
      }
      return base(url, options);
    });
    const next = await server.uploadServer(note.id, file, epoch, { slot });
    const resolve = (cancel: boolean) =>
      server.resolveUploadSlot(
        slot,
        cancel,
        mode === "writer" ? "another" : editor.writer,
        () => body === marker(slot.id),
        async () => {
          body = replaceAnchor(
            body,
            slot,
            note.id,
            slot.epoch,
            cancel ? null : next.uploadedAssetId,
          );
          return true;
        },
      );
    if (mode === "unknown")
      await db.put("outbox", {
        operation_id: "other",
        sent: true,
        library_epoch: epoch,
        note_id: note.id,
        body: { markdown: "![x](asset:original)" },
      });
    if (mode === "epoch") epoch = "epoch-b";
    if (mode === "insert") {
      await resolve(false);
      await expect(resolve(true)).rejects.toThrow();
      expect(body).toContain("asset:original");
    } else if (["cancel", "late", "old"].includes(mode)) {
      const result = resolve(true);
      if (mode === "late") {
        await started;
        await expect(resolve(false)).rejects.toThrow();
        resume();
      }
      await result;
      await expect(resolve(false)).rejects.toThrow();
      expect(body).toBe("");
      expect(await db.get("state", key)).toBeUndefined();
    } else {
      await expect(resolve(true)).rejects.toThrow();
      expect(body).toBe(marker(slot.id));
      expect(await db.get("state", key)).toBeDefined();
    }
    if (["cancel", "late"].includes(mode)) {
      expect(requests).toHaveLength(1);
      expect(requests[0]).toMatchObject({
        library_epoch: epoch,
        library_id: "lib",
        authorization_version: "1",
        upload_operation_id: slot.id,
        writer_id: editor.writer,
        note_id: note.id,
        asset_id: "original",
        sha256: slot.hash,
      });
    } else expect(requests).toEqual([]);
  },
);

it.each([
  "valid",
  "own history",
  "shared file",
  "header title",
  "foreign asset",
  "foreign history",
  "retry header title",
  "retry foreign asset",
  "retry foreign history",
  "missing",
  "no origin",
  "old revision",
  "wrong id",
  "wrong library",
  "wrong epoch",
  "wrong note epoch",
  "unloaded",
  "wrong base hash",
  "wrong body",
  "wrong hash",
  "wrong base",
  "wrong authorization",
  "empty token",
  "wrong token",
  "retry failed",
  "retry conflict",
])(
  "checks the actual covered package before publishing a late window (%s)",
  async (fault) => {
    const base = fetch,
      ids = [note.id, "note-b"];
    const { local } = await import("../src/data/note-cache");
    const { persist } = await import("../src/data/edit-session");
    const { assertSettled } = server;
    const db = await local;
    const fails = fault.startsWith("retry");
    const valid = ["valid", "own history", "shared file"].includes(fault);
    const damage = fault.replace(/^retry /, "");
    const memberFault = [
      "header title",
      "foreign asset",
      "foreign history",
    ].includes(damage);
    let r = 1,
      started!: () => void,
      resume!: () => void;
    const waiting = new Promise<void>((f) => (started = f)),
      gate = new Promise<void>((f) => (resume = f));
    const requests: string[] = [];
    const row = (id: string) => ({
      ...note,
      id,
      revision: String(r),
      markdown: id + "-" + r,
      library_id: "lib",
      library_epoch: epoch,
      authorization_version: "1",
      edit_token: id + "-proof-" + r,
      content_hash: id + "-hash-" + r,
    });
    vi.stubGlobal("fetch", async (url: string, options: RequestInit) => {
      if (offline) throw new TypeError("offline");
      const { pathname, searchParams } = new URL(url, "http://localhost");
      if (pathname.endsWith("/notes"))
        return Response.json({ data: { items: ids.map(row) } });
      if (pathname.endsWith("/changes")) {
        requests.push(searchParams.get("cursor") + "->c" + r);
        return Response.json({
          data: {
            items: ids.map((entity_id) => ({ entity_id, entity_type: "note" })),
            next_cursor: "c" + r,
            window_token: "w",
            has_more: false,
          },
        });
      }
      if (pathname.endsWith("/note-bundles")) {
        const notes = searchParams.get("note_ids")!.split(",").map(row);
        requests.push((notes.length === 2 ? "AB" : "A") + r);
        if (r === 2) {
          started();
          await gate;
        } else if (r === 3 && notes.length === 2) {
          if (fault === "retry failed" || (fails && memberFault))
            notes[1].edit_token = "";
          if (fault === "retry conflict") notes[0].revision = "2";
        }
        expect(searchParams.get("include_versions")).toBe("false");
        const assets =
          damage === "shared file" || damage === "foreign asset"
            ? notes.map((n) => ({
                id: "ref-" + n.id,
                owner_note_id: n.id,
                original_name: "shared.txt",
                mime: "text/plain",
                bytes: 12,
                sha256: "same-bytes",
                created_at: n.created_at,
              }))
            : [];
        return Response.json({ data: { notes, assets, versions: [] } });
      }
      return base(url, options);
    });
    const original = (await server.synchronize()).data!;
    const editor = openEditor(original.notes.find((n) => n.id === note.id)!);
    await persist(editor, { title: "本机", body: "D" });
    const draft = await db.get("drafts", editor.key);
    vi.resetModules();
    const peer = await loadClient();
    const other = await (await import("../src/data/note-cache")).local;
    expect(other).not.toBe(db);
    await peer.loadServer();
    const key = epoch + ":" + note.id;
    const old = await other.get("bodies", key);
    requests.length = 0;
    r = 2;
    const syncing = server.synchronize();
    await waiting;
    r = 3;
    const before = await server.ensureServerNote(note.id, true);
    const pkg = await other.get("bodies", key);
    const a = pkg.note;
    // Synthetic local damage through a separate connection. No server write.
    const patch: Record<string, object> = {
      "no origin": { origin: undefined },
      "old revision": old.note,
      "wrong id": { id: ids[1] },
      "wrong library": { origin: { ...a.origin, library_id: "other" } },
      "wrong epoch": { origin: { ...a.origin, library_epoch: "other" } },
      "wrong note epoch": { libraryEpoch: "other" },
      unloaded: { bodyLoaded: false },
      "wrong body": { body: "stale" },
      "wrong hash": { contentHash: "stale" },
      "wrong base": { origin: { ...a.origin, base_revision: "1" } },
      "wrong base hash": {
        origin: { ...a.origin, base_content_hash: "other" },
      },
      "wrong authorization": {
        origin: { ...a.origin, authorization_version: "0" },
      },
      "empty token": { origin: { ...a.origin, edit_token: "" } },
      "wrong token": { origin: { ...a.origin, edit_token: "stale" } },
    };
    if (fault === "missing") await other.delete("bodies", key);
    else if (damage === "header title") {
      const heads = await other.get("state", "cache");
      heads.data.notes.find((n: any) => n.id === note.id).title = "损坏标题";
      await other.put("state", heads, "cache");
    } else if (damage === "foreign asset") {
      const b = await other.get("bodies", epoch + ":" + ids[1]);
      expect(pkg.assets[0].noteId).toBe(note.id);
      pkg.assets.push(b.assets[0]);
      await other.put("bodies", pkg, key);
    } else if (damage === "foreign history" || damage === "own history") {
      // Existing historical rows can be present even though this sync window
      // deliberately did not request versions.
      pkg.versions.push({
        id: "old-a",
        noteId: note.id,
        title: "旧标题",
        body: "A0",
        createdAt: a.createdAt,
      });
      if (damage === "foreign history")
        pkg.versions.push({
          id: "old-b",
          noteId: ids[1],
          title: "另一篇",
          body: "B0",
          createdAt: a.createdAt,
        });
      await other.put("bodies", pkg, key);
    } else if (!valid) {
      Object.assign(a, patch[fails ? "no origin" : fault]);
      await other.put("bodies", pkg, key);
    }
    resume();
    const outcome = await syncing
      .then((result) => result.data!)
      .catch((e: Error) => e.message);
    const current = await server.ensureServerNote(note.id);
    const cache = await db.get("state", "cache");
    const cursor = (await db.get("state", "sync_cursor")).cursor;
    const revision = (id: string) =>
      current.notes.find((n) => n.id === id)!.revision;
    console.log(
      "covered",
      fault,
      ids.map(revision).join("/"),
      cursor,
      requests.join(","),
    );
    expect(await other.get("drafts", editor.key)).toEqual(draft);
    expect(draft.origin).toEqual(editor.origin);
    expect(draft.origin.base_revision).toBe("1");
    await expect(assertSettled(note.id, editor.origin!)).rejects.toThrow(
      "本机草稿",
    );
    expect(await other.getAll("outbox")).toEqual([]);
    expect(calls.some((c) => c.path.endsWith("/content"))).toBe(false);
    const result = valid ? "2" : fails ? "1" : "3";
    expect(cursor).toBe("c" + result);
    expect(cache.cursor).toBe(cursor);
    expect(ids.map(revision)).toEqual(["3", result]);
    expect(requests).toEqual([
      "c1->c2",
      "AB2",
      "A3",
      ...(valid ? [] : ["c1->c3", "AB3"]),
    ]);
    const index = await db.get("state", "body_index:" + epoch);
    for (const id of ids) {
      expect(cache.data.notes.find((n: any) => n.id === id).revision).toBe(
        revision(id),
      );
      expect(index[id]).toEqual({
        revision: revision(id),
        hash: id + "-hash-" + revision(id),
      });
    }
    if (fails) {
      expect(outcome).toContain(
        fault === "retry conflict" ? "未完整落盘" : "凭据",
      );
      expect(current).toEqual(before);
      expect(await db.get("bodies", key)).toEqual(pkg);
      expect((await db.get("bodies", epoch + ":" + ids[1])).note.body).toBe(
        ids[1] + "-1",
      );
      if (memberFault) {
        offline = true;
        vi.resetModules();
        const reload = await loadClient();
        await reload.loadServer();
        await expect(reload.ensureServerNote(note.id)).rejects.toThrow(
          "尚未缓存",
        );
        const opened = await reload.ensureServerNote(ids[1]);
        expect(opened.versions).toEqual([]);
        expect(opened.notes.find((n) => n.id === ids[1])?.body).toBe(
          ids[1] + "-1",
        );
        expect(await db.get("drafts", editor.key)).toEqual(draft);
        expect(await db.get("bodies", key)).toEqual(pkg);
        expect((await db.get("state", "sync_cursor")).cursor).toBe("c1");
      }
      return;
    }
    expect(outcome).toEqual(current);
    offline = true;
    vi.resetModules();
    const reload = await loadClient();
    await reload.loadServer();
    for (const id of ids) {
      const loaded = await reload.ensureServerNote(id);
      if (id === note.id) {
        expect(loaded.versions).toEqual(
          fault === "own history" ? pkg.versions : [],
        );
        if (damage === "shared file" || damage === "foreign asset") {
          expect(
            loaded.assets.filter((x) => x.noteId === id).map((x) => x.id),
          ).toEqual(["ref-" + id]);
          expect(
            (await db.get("bodies", key)).assets.map((x: any) => x.noteId),
          ).toEqual([id]);
        }
      }
      const n = loaded.notes.find((n) => n.id === id)!;
      expect(n.title).toBe(note.title);
      const v = revision(id);
      expect(n).toMatchObject({
        body: id + "-" + v,
        revision: v,
        contentHash: id + "-hash-" + v,
        origin: {
          library_id: "lib",
          library_epoch: epoch,
          authorization_version: "1",
          base_revision: v,
          base_content_hash: id + "-hash-" + v,
          edit_token: id + "-proof-" + v,
        },
      });
    }
  },
);

function raceReadBack(write: (path: string, options: RequestInit) => Response | undefined) {
  const base = fetch;
  let readingSync = false;
  let reads = 0;
  vi.stubGlobal("fetch", async (url: string, options: RequestInit = {}) => {
    const result = write(url, options);
    if (result) return result;
    if (!readingSync && url.endsWith("note_ids=" + note.id) && ++reads === 1) {
      readingSync = true;
      await server.synchronize();
      readingSync = false;
    }
    return base(url, options);
  });
  return () => {
    expect(reads).toBe(2);
    expect(calls.filter((r) => r.path === "/sync/changes")).toHaveLength(1);
  };
}

it.each(["pin", "metadata", "undo", "restore", "content"])(
  "reads back a committed %s once more if a sync wins the cache transaction",
  async (action) => {
    const original = (await server.loadServer()).notes[0];
    const id = original.id;
    let writes = 0;
    const part = action === "undo" ? "structure/undo" : action;
    const verify = raceReadBack((url) => {
      if (!url.endsWith("/notes/" + id + "/" + part)) return;
      writes++;
      if (action === "content") return;
      note.revision = "2";
      note.is_pinned = true;
      return Response.json({ data: { id, library_epoch: epoch } });
    });
    function commit() {
      if (action === "undo")
        return server.undoStructure(original, "1", {
          event_id: "event",
          field: "is_pinned",
          before: true,
          after: false,
          time: "",
          source: "user",
          available: true,
        });
      if (action === "content")
        return server.executeServer({
          type: "note.content",
          session: openEditor(original),
          id,
          title: original.title,
          body: "写入已完成",
          manual: true,
        });
      if (action === "restore")
        return server.executeServer({
          type: "history.restore", original, id, versionId: "v1", token: "ok",
        });
      return server.executeServer({
        type: "note.meta",
        original,
        id,
        patch: action === "pin" ? { pinned: true } : { remark: "核对" },
      });
    }

    const data = await commit();
    expect(writes).toBe(1);
    verify();
    expect(data.notes[0].revision).toBe("2");
    if (action === "content") expect(data.notes[0].body).toBe("写入已完成");
    else expect(data.notes[0].pinned).toBe(true);
  },
);

it("keeps the uploaded asset ID when a sync races the final read", async () => {
  const file = new File(["image"], "test.png", { type: "image/png" });
  const { checksum } = await import("../src/data/sha256");
  const hash = await checksum(file);
  let uploads = 0;
  const verify = raceReadBack((url) => {
    if (url.endsWith("/uploads")) {
      uploads++;
      return Response.json({ data: { upload_id: "upload" } });
    }
    if (url.includes("/uploads/upload?"))
      return Response.json({
        data: {
          state: "finalized",
          note_id: note.id,
          received_bytes: file.size,
          asset_id: "original",
          sha256: hash,
        },
      });
  });
  const data = await server.uploadServer(note.id, file, epoch);
  expect(data.uploadedAssetId).toBe("original");
  expect(uploads).toBe(1);
  verify();
});

it.each(["second", "library", "permission", "newer"] as const)(
  "limits a committed pin read-back after a %s conflict",
  async (mode) => {
    const { local } = await import("../src/data/note-cache");
    const db = await local;
    const original = (await server.loadServer()).notes[0];
    const base = fetch;
    let nested = false;
    let reads = 0;
    let writes = 0;
    let renewed = false;
    vi.stubGlobal("fetch", async (url: string, options: RequestInit = {}) => {
      if (url.endsWith("/pin")) {
        writes++;
        note.is_pinned = true;
        note.revision = "2";
        return Response.json({ data: { id: note.id, library_epoch: epoch } });
      }
      const response = await base(url, options);
      if (renewed && url.endsWith("/bootstrap")) {
        const { data } = await response.json();
        return Response.json({ data: { ...data, authorization_version: "2" } });
      }
      if (nested || !url.endsWith("note_ids=" + note.id)) return response;
      reads++;
      if (mode === "newer") {
        await db.put("state", { [note.id]: { revision: "3" } }, "body_index:" + epoch);
      } else if (reads === 1) {
        nested = true;
        await server.synchronize();
        nested = false;
        if (mode === "library") epoch = "epoch-b";
        renewed = mode === "permission";
      } else {
        await db.put("state", { epoch, cursor: "later" }, "sync_cursor");
      }
      return response;
    });

    const messages = {
      second: "其他页面已推进同步",
      library: "知识库已切换",
      permission: "原读取已隔离",
      newer: "本机已有较新版本",
    };
    await expect(
      server.executeServer({
        type: "note.meta",
        id: note.id,
        original,
        patch: { pinned: true },
      }),
    ).rejects.toThrow(messages[mode]);
    expect(writes).toBe(1);
    expect(reads).toBe(mode === "second" ? 2 : 1);
    if (mode === "second")
      expect(await db.get("state", "sync_cursor")).toEqual({ epoch, cursor: "later" });
    if (mode === "newer")
      expect((await db.get("state", "body_index:" + epoch))[note.id].revision).toBe("3");
  },
);

it("re-reads a created note without posting twice when sync commits during the read", async () => {
  const original = fetch;
  const input = (await server.loadServer()).notes[0];
  let writes = 0;
  let reads = 0;
  vi.stubGlobal("fetch", async (url: string, options: RequestInit = {}) => {
    if (url === "/api/v1/notes" && options.method === "POST") {
      writes++;
      return Response.json({
        data: { id: "new-note", library_id: "lib", library_epoch: epoch },
      });
    }
    if (url.endsWith("note_ids=new-note")) {
      if (++reads === 1) await server.synchronize();
      const created = {
        ...note,
        id: "new-note",
        library_id: "lib",
        library_epoch: epoch,
        authorization_version: "1",
        content_hash: "new-hash",
        edit_token: "new-proof",
      };
      return Response.json({
        data: { notes: [created], assets: [], versions: [] },
      });
    }
    return original(url, options);
  });
  const placeholder = { ...input, id: "placeholder" };
  const data = await server.createOnce(placeholder);
  expect(server.resolveCreated(placeholder)).toBe("new-note");
  expect(data.notes.find((n) => n.id === "new-note")?.origin).toMatchObject({
    edit_token: "new-proof",
  });
  expect([writes, reads]).toEqual([1, 2]);
});

it.each(["offline", "receipt", "503", "wrong id", "empty", "epoch", "revoked"])(
  "keeps a committed creation until its exact online read succeeds (%s)",
  async (fault) => {
    const base = fetch;
    const input = {
      ...(await server.loadServer()).notes[0],
      title: "合成新建",
      body: "合成输入",
    };
    const posts: any[] = [],
      receipts: string[] = [],
      reads: string[] = [],
      navigation: string[] = [];
    const slots = vi.spyOn(sessionStorage, "setItem");
    let committed = false,
      broken = true,
      auth = "1",
      lose = fault === "receipt";
    const created = () => ({
      ...note,
      ...posts.at(-1),
      id: "created-" + posts.length,
      edit_token: "created-proof",
      content_hash: "created-hash",
    });
    vi.stubGlobal("fetch", async (url: string, options: RequestInit) => {
      const { pathname, searchParams } = new URL(url, "http://localhost");
      if (pathname.endsWith("/notes") && options.method === "POST") {
        posts.push(JSON.parse(String(options.body)));
        if (lose) {
          offline = true;
          throw new TypeError("response lost");
        }
        committed = true;
        return Response.json({ data: created() });
      }
      if (pathname.includes("/operations/")) {
        receipts.push(pathname.split("/").at(-1)!);
        committed = true;
        return Response.json({
          data: { state: "committed", result: created() },
        });
      }
      if (pathname.endsWith("/bootstrap") && auth !== "1") {
        const body = await (await base(url, options)).json();
        body.data.authorization_version = auth;
        return Response.json(body);
      }
      if (
        committed &&
        broken &&
        fault !== "503" &&
        fault !== "empty" &&
        fault !== "wrong id"
      )
        throw new TypeError("connection lost after commit");
      if (
        pathname.endsWith("/note-bundles") &&
        searchParams.get("note_ids")?.includes("created-")
      ) {
        reads.push(searchParams.get("note_ids")!);
        if (broken && fault === "503")
          return Response.json(
            { error: { message: "later" } },
            { status: 503 },
          );
        const notes =
          broken && fault === "empty"
            ? []
            : [
                broken && fault === "wrong id"
                  ? { ...created(), id: note.id }
                  : created(),
              ];
        return Response.json({ data: { notes, assets: [], versions: [] } });
      }
      return base(url, options);
    });
    let repo = await import("../src/data/repository");
    const initial = { ...input, id: "first" };
    const click = async (note: typeof input) => {
      const execute = repo.demoMode ? server.executeServer : repo.execute;
      const data = await execute({ type: "note.create", note });
      navigation.push(server.resolveCreated(note));
      return data;
    };
    async function reload() {
      vi.resetModules();
      server = await loadClient();
      repo = await import("../src/data/repository");
      await server.loadServer();
    }
    if (lose) {
      await expect(click({ ...input, id: "lost" })).rejects.toThrow();
      offline = lose = false;
      await reload();
    }
    const first = await click(initial).then(
      () => "resolved",
      (error: Error) => error.message,
    );
    const target = server.resolveCreated(initial);
    const slot = slots.mock.calls.find(([key]) =>
      key.startsWith("gulunote.create."),
    )![0];
    const legacy = new Blob([
      JSON.stringify([input.section, input.folderId || null, input.title, input.body]),
    ]);
    const digest = await crypto.subtle.digest("SHA-256", await legacy.arrayBuffer());
    expect(slot).toBe("gulunote.create." + Buffer.from(digest).toString("hex"));
    const saved = sessionStorage.getItem(slot);
    const early = [...navigation];
    committed = false;
    broken = false;
    if (fault === "epoch") epoch = "epoch-b";
    if (fault === "revoked") auth = "2";
    await reload();
    const attempts = await Promise.allSettled([
      click({ ...input, id: "retry" }),
      click({ ...input, id: "double" }),
    ]);
    console.log(
      "creation",
      repo.demoMode ? "server" : "repository",
      fault,
      first,
      early,
      posts.length,
      receipts.length,
      reads,
      navigation,
    );
    expect(first).toContain("已创建");
    expect(target).toBe("first");
    expect(early).toEqual([]);
    expect(saved).not.toContain("合成");
    expect(JSON.parse(saved!)).toMatchObject({
      operation_id: posts[0].operation_id,
      created_id: "created-1",
    });
    expect(posts).toHaveLength(1);
    expect(receipts).toEqual(
      fault === "receipt" ? [posts[0].operation_id] : [],
    );
    if (fault === "epoch" || fault === "revoked") {
      expect(attempts.map((a) => a.status)).toEqual(["rejected", "rejected"]);
      expect(navigation).toEqual([]);
      expect(sessionStorage.getItem(slot)).toBe(saved);
      expect(reads).toEqual([]);
      return;
    }
    for (const a of attempts) {
      if (a.status !== "fulfilled") throw a.reason;
      expect(a.value.notes.find((n) => n.id === "created-1")).toMatchObject({
        body: input.body,
        origin: { edit_token: "created-proof" },
      });
    }
    expect(navigation).toEqual(["created-1", "created-1"]);
    expect(reads.at(-1)).toBe("created-1");
    expect(sessionStorage.getItem(slot)).toBeNull();
    await click({ ...input, id: "another" });
    expect(posts).toHaveLength(2);
    expect(posts[0].operation_id).not.toBe(posts[1].operation_id);
    expect(navigation.at(-1)).toBe("created-2");
  },
);

it.each(["header", "version", "asset", "body id", "body title", "index"])(
  "refuses an unrelated package on offline open without a preceding sync (%s)",
  async (fault) => {
    const db = await (await import("../src/data/note-cache")).local;
    const key = epoch + ":" + note.id;
    const cache = await db.get("state", "cache");
    const bundle = await db.get("bodies", key);
    if (fault === "header") {
      cache.data.notes[0].title = "仅换头标题";
      await db.put("state", cache, "cache");
    } else if (fault === "index") {
      await db.put("state", {}, "body_index:" + epoch);
    } else {
      if (fault === "version")
        bundle.versions.push({
          id: "v",
          noteId: "note-b",
          title: "B0",
          body: "他篇版本",
        });
      if (fault === "asset")
        bundle.assets.push({ id: "ref-b", noteId: "note-b", name: "B.txt" });
      if (fault === "body id") bundle.note.id = "note-b";
      if (fault === "body title") bundle.note.title = "另一标题";
      await db.put("bodies", bundle, key);
    }
    offline = true;
    vi.resetModules();
    const reload = await loadClient();
    await reload.loadServer();
    await expect(reload.ensureServerNote(note.id)).rejects.toThrow("尚未缓存");
    expect(await db.get("bodies", key)).toEqual(bundle);
  },
);

it.each(["own", "foreign list", "foreign detail"])(
  "runs History list and selected version reads after reopening cached content (%s)",
  async (mode) => {
    offline = true;
    vi.resetModules();
    const reload = await loadClient();
    await reload.loadServer();
    const data = await reload.ensureServerNote(note.id);
    const React = await import("react");
    const { componentHost } = await import("./react-host");
    vi.doMock("../src/data/context", () => ({ useLibrary: () => ({ data }) }));
    vi.doMock("../src/data/repository", async (load) => ({
      ...(await load<typeof import("../src/data/repository")>()),
      demoMode: false,
    }));
    const { History } = await import("../src/components/EditorPanels");
    const { root } = componentHost();
    const requests: string[] = [];
    const path = "/api/v1/notes/" + note.id + "/versions";
    const row = {
      id: "v1",
      note_id: note.id,
      title: "旧标题",
      library_epoch: epoch,
      library_id: "lib",
      content_hash: "v1hash",
      created_at: note.created_at,
    };
    vi.stubGlobal("fetch", async (url: string) => {
      requests.push(url);
      if (url === path)
        return Response.json({
          data: {
            items: [
              { ...row, note_id: mode === "foreign list" ? "note-b" : note.id },
            ],
          },
        });
      return Response.json({
        data: {
          ...row,
          note_id: mode === "foreign detail" ? "note-b" : note.id,
          markdown: mode === "own" ? "A0" : "B0",
        },
      });
    });
    let select: (() => void) | undefined;
    let message = "",
      preview = "";
    function Observe() {
      // Execute the panel hooks and observe its output before DOM rendering.
      const panel = History({
        note: data.notes[0],
        onClose: vi.fn(),
        onRestore: vi.fn(),
      });
      const visit = (child: React.ReactNode) => {
        if (!React.isValidElement<any>(child)) return;
        const {
          className,
          children,
          onClick,
          message: error,
        } = child.props as {
          className?: string;
          children?: React.ReactNode;
          onClick?: () => void;
          message?: string;
        };
        if (className?.includes("history-row")) select = onClick;
        if (error) message = error;
        if (child.type === "pre") preview = String(children);
        React.Children.forEach(children, visit);
      };
      visit(panel);
      return null;
    }
    try {
      root.render(React.createElement(Observe));
      if (mode === "foreign list") {
        await vi.waitFor(() => expect(message).toContain("原知识库已变化"));
        expect(select).toBeUndefined();
        expect(requests).toEqual([path]);
      } else {
        await vi.waitFor(() => expect(select).toBeDefined());
        select!();
        if (mode === "foreign detail")
          await vi.waitFor(() => expect(message).toContain("历史版本已变化"));
        else await vi.waitFor(() => expect(preview).toBe("A0"));
        expect(requests).toEqual([path, path + "/v1"]);
      }
      if (mode !== "own") expect(preview).toBe("");
    } finally {
      root.unmount();
      vi.doUnmock("../src/data/repository");
      vi.doUnmock("../src/data/context");
      vi.unstubAllGlobals();
    }
  },
);

it.each(["complete", "changed"])(
  "checks the v1 title and Markdown digest before offline publication (%s)",
  async (mode) => {
    const db = await (await import("../src/data/note-cache")).local;
    const key = epoch + ":" + note.id;
    const cache = await db.get("state", "cache");
    const bundle = await db.get("bodies", key);
    // backend/app/core/types.py content_hash("原文", "服务端正文")
    const digest =
      "971adfe0286486363d67979a5851d4098ddf78aa6b4be5c768ffec20f3fde072";
    for (const row of [cache.data.notes[0], bundle.note]) {
      row.contentHash = digest;
      row.origin.base_content_hash = digest;
    }
    if (mode === "changed") bundle.note.body = "同键异篇";
    bundle.assets = [{ id: "ref-a", noteId: note.id, name: "shared.txt" }];
    await db.put("bodies", bundle, key);
    await db.put("state", cache, "cache");
    await db.put(
      "state",
      { [note.id]: { revision: "1", hash: digest } },
      "body_index:" + epoch,
    );
    offline = true;
    vi.resetModules();
    const reload = await loadClient();
    await reload.loadServer();
    const { cachedBody } = await import("../src/data/note-cache");
    expect(!!(await cachedBody(epoch, note.id))).toBe(mode === "complete");
    const reading = reload.ensureServerNote(note.id);
    if (mode === "changed") await expect(reading).rejects.toThrow("尚未缓存");
    else {
      const data = await reading;
      expect(data.notes[0].body).toBe(note.markdown);
      expect(data.assets).toEqual(bundle.assets);
    }
  },
);

async function clickOfflinePin(
  data: Awaited<ReturnType<typeof server.loadServer>>,
) {
  const React = await import("react");
  const { componentHost } = await import("./react-host");
  let message = "",
    label = "",
    click: (() => void) | undefined;
  const replace = vi.fn();
  vi.doMock("../src/data/context", () => ({
    useLibrary: () => ({
      data: { ...data, listingGeneration: undefined },
      replace,
      notify: (s: string) => {
        message = s;
      },
    }),
  }));
  vi.doMock("react-router-dom", async (load) => ({
    ...(await load<typeof import("react-router-dom")>()),
    useLocation: () => ({ pathname: "/inbox" }),
    useParams: () => ({}),
    useNavigate: () => vi.fn(),
  }));
  vi.doMock("../src/components/ResizeHandle", () => ({
    usePanelWidth: () => [300, { value: 300, onChange: vi.fn() }],
    useAvailableWidth: () => 1100,
    ResizeHandle: () => null,
  }));
  const { Library } = await import("../src/pages/Library");
  const { root, host } = componentHost();
  let openMenu: (() => void) | undefined;
  function Observe() {
    const visit = (child: React.ReactNode) => {
      if (!React.isValidElement(child)) return;
      const { children, action, onClick, ...props } = child.props as {
        children?: React.ReactNode;
        action?: React.ReactNode;
        onClick?: (event?: { currentTarget: HTMLElement }) => void;
        "aria-haspopup"?: string;
      };
      if (action) visit(action);
      if (
        child.type === "button" &&
        props["aria-haspopup"] === "menu" &&
        onClick
      ) {
        openMenu = () =>
          onClick({ currentTarget: host as unknown as HTMLElement });
      }
      if (
        child.type === "button" &&
        typeof children === "string" &&
        ["固定离线缓存", "取消离线固定", "正在缓存正文…"].includes(children)
      ) {
        label = children;
        click = onClick;
      }
      React.Children.forEach(children, visit);
    };
    visit(Library());
    return null;
  }
  try {
    root.render(React.createElement(Observe));
    await vi.waitFor(() => expect(openMenu).toBeDefined());
    openMenu!();
    await vi.waitFor(() => expect(label).toBe("固定离线缓存"));
    click!();
    await vi.waitFor(() => {
      expect(message).not.toBe("");
      expect(label).not.toBe("正在缓存正文…");
    });
    return {
      message,
      label,
      published: replace.mock.calls[0]?.[0] as typeof data | undefined,
    };
  } finally {
    root.unmount();
    vi.doUnmock("../src/data/context");
    vi.doUnmock("react-router-dom");
    vi.doUnmock("../src/components/ResizeHandle");
  }
}

it.each([
  "token",
  "auth",
  "epoch",
  "repin token",
  "repin auth",
  "repin epoch",
  "complete",
  "legacy",
  "renew",
  "grant",
  "repin grant",
  "denied",
  "repin denied",
  "list denied",
  "empty",
  "stale response",
  "extra response",
  "late change",
])("pins only packages that survive a cold offline open (%s)", async (mode) => {
  const base = fetch;
  const { local } = await import("../src/data/note-cache");
  const { persist } = await import("../src/data/edit-session");
  const db = await local;
  const ids = [note.id, "note-b"];
  const key = (id: string) => epoch + ":" + id;
  const legacy = mode === "legacy",
    repin = mode.startsWith("repin ");
  const kind = mode.replace(/^repin /, "");
  const fault = [
    "token",
    "auth",
    "epoch",
    "empty",
    "stale response",
    "extra response",
    "late change",
  ].includes(kind);
  const failed = [
    "denied",
    "list denied",
    "empty",
    "stale response",
    "extra response",
    "late change",
  ].includes(kind);
  const origin = {
    library_id: "lib",
    library_epoch: epoch,
    tree_revision: "1",
  };
  let auth = "1",
    lazy = false,
    pinning = false;
  const reads: string[] = [];
  const row = (id: string) => ({
    ...note,
    ...origin,
    id,
    section_id: "section-a",
    folder_id: id === ids[1] ? "kept" : "root-a",
    title: id + " title",
    markdown: id + " body",
    content_hash: "hash-" + id,
    authorization_version: auth,
    edit_token: legacy ? undefined : id + "-proof-" + auth,
  });
  vi.stubGlobal("fetch", async (url: string, options: RequestInit) => {
    if (offline) throw new TypeError("offline");
    const { pathname, searchParams } = new URL(url, "http://localhost");
    if (pathname.endsWith("/bootstrap")) {
      const { data } = await (await base(url, options)).json();
      data.capabilities.lazy_notes = lazy;
      data.capabilities.note_recovery_v1 = !legacy;
      data.authorization_version = auth;
      if (pinning && kind === "renew") data.csrf_token = "renewed";
      return Response.json({ data });
    }
    if (pathname.endsWith("/sync/catalog"))
      return Response.json({
        data: {
          ...origin,
          folders: [
            {
              id: "kept",
              name: "B目录",
              section_id: "section-a",
              parent_id: "root-a",
              revision: "1",
            },
          ],
          assets: [],
          tags: [],
          opened: [],
        },
      });
    if (pathname.endsWith("/notes") && pinning && kind === "list denied")
      return Response.json(
        { error: { message: "当前无权读取目录" } },
        { status: 403 },
      );
    if (pathname.endsWith("/notes"))
      return Response.json({
        data: {
          ...origin,
          items: ids
            .filter(
              (id) => searchParams.get("under") !== "kept" || id === ids[1],
            )
            .map((id) => ({
              ...row(id),
              markdown: undefined,
              edit_token: undefined,
            })),
        },
      });
    if (pathname.endsWith("/note-bundles")) {
      const requested = searchParams.get("note_ids")!;
      const notes = requested.split(",").map(row);
      if (pinning) {
        reads.push(requested);
        if (kind === "denied")
          return Response.json(
            { error: { message: "当前无权读取" } },
            { status: 403 },
          );
        if (kind === "empty") notes.length = 0;
        if (kind === "stale response") notes[0].authorization_version = "0";
        if (kind === "extra response")
          notes.push({ ...row(ids[1]), markdown: "不应覆盖" });
        if (kind === "late change") auth = "2";
      }
      return Response.json({ data: { notes, assets: [], versions: [] } });
    }
    return base(url, options);
  });
  let data = await server.loadServer();
  const editor = openEditor(data.notes[0]);
  await persist(editor, { title: "草稿", body: "原输入" });
  const draft = await db.get("drafts", editor.key);
  lazy = true;
  if (repin) {
    await server.pinOfflineFolder("inbox", null);
    await server.unpinOfflineFolder("inbox", null);
    vi.resetModules();
    server = await loadClient();
    data = await server.loadServer();
  }
  if (fault) {
    const pkg = await db.get("bodies", key(note.id));
    if (kind === "auth") pkg.note.origin.authorization_version = "0";
    else if (kind === "epoch") pkg.note.libraryEpoch = "other";
    else delete pkg.note.origin.edit_token;
    await db.put("bodies", pkg, key(note.id));
  }
  if (mode === "repin denied") await server.pinOfflineFolder("inbox", "kept");
  if (kind === "grant" || kind === "denied" || kind === "list denied") {
    // No local corruption. A renewal advances the reported authorization
    // version, then a normal single-note read makes B current before pinning.
    auth = "2";
    await server.connect();
    data = await server.ensureServerNote(ids[1], true);
  }
  const priorA = await db.get("bodies", key(ids[0])),
    priorB = await db.get("bodies", key(ids[1]));
  const before = await server.offlinePins();
  if (mode === "repin denied")
    expect(before).toEqual([{ section: "inbox", folderId: "kept" }]);
  pinning = true;
  const ui = await clickOfflinePin(data);
  const pins = await server.offlinePins();
  const cached = ui.published?.notes.find((n) => n.id === note.id)?.cached;
  offline = true;
  vi.resetModules();
  const cold = await loadClient();
  await cold.loadServer();
  const open = async (id: string) =>
    cold.ensureServerNote(id).then(
      (s) => s.notes.find((n) => n.id === id),
      () => undefined,
    );
  const a = await open(note.id),
    b = await open(ids[1]);
  console.log(
    "pin-cold",
    mode,
    reads.join(",") || "-",
    ui.label,
    ui.message,
    pins.length,
    cached,
    a?.body,
    b?.body,
  );
  expect(await db.get("drafts", editor.key)).toEqual(draft);
  expect(editor.origin).toEqual(draft.origin);
  expect(await db.getAll("outbox")).toEqual([]);
  expect(await db.get("bodies", key(ids[1]))).toEqual(priorB);
  expect(calls.some((c) => c.path.endsWith("/content"))).toBe(false);
  expect(reads).toEqual(
    fault || kind === "grant" || kind === "denied" ? [note.id] : [],
  );
  expect(b?.body).toBe(kind === "late change" ? undefined : "note-b body");
  if (failed) {
    expect(ui.message).not.toContain("已固定");
    if (kind === "denied" || kind === "list denied")
      expect(ui.message).toContain("无权读取");
    expect(ui.published).toBeUndefined();
    expect(ui.label).toBe("固定离线缓存");
    expect(pins).toEqual(before);
    expect(await db.get("bodies", key(note.id))).toEqual(priorA);
    expect(a).toBeUndefined();
  } else {
    expect(ui.message).toContain("已固定");
    expect(ui.label).toBe("取消离线固定");
    expect(pins).toEqual([{ section: "inbox", folderId: null }]);
    expect(cached).toBe(true);
    expect(a?.body).toBe("note-a body");
    expect(a?.revision).toBe("1");
    if (legacy) expect(a?.origin).toBeUndefined();
    else
      expect(a?.origin).toMatchObject({
        authorization_version: auth,
        edit_token: note.id + "-proof-" + auth,
      });
  }
});

it("keeps rejected settings separate from confirmed values and never splits the batch", async () => {
  const { saveSettings, pendingSettings, settingsKey } = await import(
    "../src/data/settings"
  );
  const values = (await server.loadServer()).preferences;
  const edited = { ...values, historyLimit: 1, timezone: "Invalid/Zone" };
  const key = settingsKey(values.settingsScope!, "editor");
  const sent: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string, options: RequestInit = {}) => {
      sent.push(input);
      if (input.endsWith("/bootstrap"))
        return Response.json({
          data: {
            library_id: "lib",
            library_epoch: epoch,
            authorization_version: "1",
            capabilities: {
              management: true,
              settings_batch_v1: true,
              feature_state: { revision: "0" },
            },
          },
        });
      const body = JSON.parse(String(options.body));
      expect(body.changes.map((c: any) => c.key)).toEqual([
        "version_limit",
        "timezone",
      ]);
      return Response.json(
        { error: { message: "Invalid timezone" } },
        { status: 422 },
      );
    }),
  );
  await expect(saveSettings(edited, values, {}, "editor")).rejects.toThrow(
    "Invalid timezone",
  );
  expect(sent).toEqual(["/api/v1/bootstrap", "/api/v1/settings/preview"]);
  expect(pendingSettings(key)?.values).toEqual(edited);
  expect(values.historyLimit).toBe(20);
  expect(pendingSettings(settingsKey("other", "editor"))).toBeUndefined();
});

it("keeps a lost settings response for receipt lookup only", async () => {
  const { saveSettings, pendingSettings, settingsKey, checkSettings } =
    await import("../src/data/settings");
  const values = (await server.loadServer()).preferences;
  const edited = { ...values, aiEnabled: true };
  const key = settingsKey(values.settingsScope!, "features");
  let posts = 0;
  vi.stubGlobal("window", { confirm: () => true });
  try {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: string) => {
        if (input.endsWith("/bootstrap"))
          return Response.json({
            data: {
              library_id: "lib",
              library_epoch: epoch,
              authorization_version: "1",
              capabilities: {
                management: true,
                settings_batch_v1: true,
                feature_state: { revision: "0" },
              },
            },
          });
        if (input.endsWith("/preview"))
          return Response.json({
            data: { confirmed: ["settings"], history: {}, previous: {} },
          });
        if (input.includes("/operations/"))
          return Response.json({ data: { state: "unknown" } });
        posts++;
        throw new TypeError("offline");
      }),
    );
    await expect(saveSettings(edited, values, {}, "features")).rejects.toThrow(
      "待核对",
    );
    const pending = pendingSettings(key)!;
    expect(pending.operation).toBeTruthy();
    expect(await checkSettings(values.settingsScope!, pending.operation!)).toBe(
      false,
    );
    await expect(saveSettings(edited, values, {}, "features")).rejects.toThrow(
      "核对",
    );
    expect(posts).toBe(1);
  } finally {
    vi.unstubAllGlobals();
  }
});

it("does not reauthorize model requests after a stop and restart", async () => {
  const fetcher = vi.fn(async () =>
    Response.json({
      data: {
        library_id: "lib",
        library_epoch: epoch,
        capabilities: { ai: true, feature_state: { version: "new-grant" } },
      },
    }),
  );
  vi.stubGlobal("fetch", fetcher);
  await expect(server.api("/providers/service/models")).rejects.toThrow(
    "权限已变化",
  );
  expect(fetcher.mock.calls).toHaveLength(1);
  expect(fetcher).toHaveBeenCalledWith("/api/v1/bootstrap", expect.anything());
});

it("uses only a scoped, explicit recovery group, never a listing or a namesake", async () => {
  await server.connect();
  const scope = server.recoveryScope();
  const folder = { kind: "folder", id: "group-1" };
  const original = { kind: "note", id: note.id };
  const fetchGroup = vi.fn(async (url: string) => {
    const path = new URL(url, "http://localhost");
    expect(path.pathname).toBe("/api/v1/trash");
    expect(Object.fromEntries(path.searchParams)).toEqual({
      library_id: "lib",
      library_epoch: epoch,
      note_id: note.id,
    });
    return Response.json({ data: { group: folder } });
  });
  vi.stubGlobal("fetch", fetchGroup);
  expect(await server.recoveryGroup(note.id, "lib.previous")).toBeNull();
  expect(fetchGroup).not.toHaveBeenCalled();
  expect(await server.recoveryGroup(note.id, scope)).toEqual(folder);
  fetchGroup.mockResolvedValueOnce(
    Response.json({ data: { group: original } }),
  );
  expect(await server.recoveryGroup(note.id, scope)).toEqual(original);
  for (const result of [
    { items: [original] },
    {},
    { group: null },
    { group: { kind: "note", id: "same-title" } },
    { group: { kind: "folder", id: "../other" } },
    { group: { kind: "unknown", id: note.id } },
  ]) {
    fetchGroup.mockResolvedValueOnce(Response.json({ data: result }));
    expect(await server.recoveryGroup(note.id, scope)).toBeNull();
  }
  fetchGroup.mockRejectedValueOnce(new TypeError("offline"));
  expect(await server.recoveryGroup(note.id, scope)).toBeNull();
});

it.each(["epoch", "permission"])(
  "drops a delayed recovery answer after a change of %s",
  async (change) => {
    await server.connect();
    const original = fetch;
    let release!: (result: Response) => void;
    vi.stubGlobal(
      "fetch",
      () =>
        new Promise<Response>((resolve) => {
          release = resolve;
        }),
    );
    const pending = server.recoveryGroup(note.id, server.recoveryScope());
    vi.stubGlobal("fetch", original);
    if (change === "epoch") epoch = "epoch-b";
    else
      vi.stubGlobal("fetch", async () =>
        Response.json({
          data: {
            library_id: "lib",
            library_epoch: epoch,
            authorization_version: "2",
            capabilities: { management: true },
          },
        }),
      );
    await server.connect();
    release(Response.json({ data: { group: { kind: "note", id: note.id } } }));
    expect(await pending).toBeNull();
  },
);

it.each([
  ["request", 200],
  ["request", 409],
  ["analysis", 200],
  ["group", 409],
] as const)(
  "keeps the newer uncertain operation when an older %s returns %i",
  async (kind, lateStatus) => {
    await server.connect();
    const { applyAnalysis, applySuggestions } = await import("../src/lib/analysis");
    const result = {
      id: "analysis-a",
      created_at: note.created_at,
      state: "completed",
      analysis: {
        note_id: note.id,
        source_revision: "1",
        tree_revision: "2",
        content_hash: "body",
        state: "completed",
      },
      apply_origin: {
        library_id: "lib",
        library_epoch: epoch,
        authorization_version: "1",
        edit_token: "test",
      },
      result_json: {
        summary: "摘要",
        keywords: [],
        tag_suggestions: [],
        folder_candidates: [],
      },
    };
    const baseFetch = globalThis.fetch;
    const writes: { id: string; finish: (status: number) => void }[] = [];
    vi.stubGlobal("window", { dispatchEvent: vi.fn() });
    vi.stubGlobal("fetch", (url: string, options: RequestInit) => {
      if (url.endsWith("/bootstrap")) return baseFetch(url, options);
      return new Promise<Response>((resolve) => {
        writes.push({
          id: JSON.parse(String(options.body)).operation_id,
          finish: (status) =>
            resolve(Response.json({ data: { items: {} } }, { status })),
        });
      });
    });
    const send = () => {
      if (kind === "request")
        return server.writeRecoverable("/templates", { name: "模板" }, "template");
      if (kind === "analysis") return applyAnalysis(result, "", ["标记"]);
      return applySuggestions([{ result, folder: "", tags: ["标记"] }]);
    };
    const start = async () => {
      const n = writes.length;
      const response = send();
      await vi.waitFor(() => expect(writes).toHaveLength(n + 1), { interval: 1 });
      return { ...writes[n], response };
    };
    try {
      const first = await start();
      const delayed = await start();
      expect(delayed.id).toBe(first.id);
      first.finish(200);
      await first.response;
      const next = await start();
      expect(next.id).not.toBe(first.id);
      next.finish(503);
      await expect(next.response).rejects.toMatchObject({ status: 503 });
      delayed.finish(lateStatus);
      if (lateStatus === 200) await delayed.response;
      else await expect(delayed.response).rejects.toMatchObject({ status: 409 });
      const retry = await start();
      retry.finish(200);
      await retry.response;
      expect(retry.id).toBe(next.id);
    } finally {
      vi.unstubAllGlobals();
    }
  },
);

it("checks an uncertain question by original receipt across renewal and reload, and never replaces a pending intent", async () => {
  const path = "/ai/questions",
    context = "original-chat",
    body = { question: "same", provider_id: "one" };
  const key =
    "gulunote.request." + JSON.stringify([epoch, path, context, body]);
  const posts: { operation: string; grant: string | null }[] = [],
    reads: string[] = [];
  let grant = "test-grant",
    committed = false;
  const confirm = vi.fn(() => true);
  vi.stubGlobal("window", { confirm });
  vi.stubGlobal("fetch", async (url: string, options: RequestInit = {}) => {
    if (url.endsWith("/ai/scope-preview")) {
      expect(new Headers(options.headers).get("X-Feature-Version")).toBe(grant);
      const body = JSON.parse(String(options.body));
      expect(body).toMatchObject({
        library_id: "lib",
        library_epoch: epoch,
        authorization_version: "1",
      });
      return Response.json({
        data: {
          confirmation: "proof-" + body.operation_id,
          expires: 123,
          previews: [{}],
        },
      });
    }
    if (url.endsWith("/bootstrap"))
      return Response.json({
        data: {
          library_id: "lib",
          library_epoch: epoch,
          authorization_version: "1",
          csrf_token: "renewed",
          capabilities: { ai: true, feature_state: { version: grant } },
        },
      });
    if (url.includes("/operations/")) {
      reads.push(url);
      return Response.json({
        data: committed
          ? { state: "committed", result: { request_id: "known" } }
          : { state: "unknown" },
      });
    }
    if (url.endsWith("/ai/requests/known"))
      return Response.json({ data: { id: "known", state: "completed" } });
    if (!url.endsWith(path)) throw Error(url);
    const sent = JSON.parse(String(options.body));
    expect(sent.confirmation).toBe("proof-" + sent.operation_id);
    posts.push({
      operation: JSON.parse(String(options.body)).operation_id,
      grant: new Headers(options.headers).get("X-Feature-Version"),
    });
    if (posts.length === 1) throw TypeError("lost");
    return Response.json({ data: { request_id: "new-job" } });
  });
  try {
    const send = (direct = false) =>
      server.writeRecoverable(path, body, context, direct ? {
        review: false, signal: new AbortController().signal,
      } : undefined);
    await expect(send()).rejects.toThrow("待核对");
    const original = posts[0].operation;
    const saved = sessionStorage.getItem(key)!;
    expect(JSON.parse(saved)[0]).toMatchObject({
      operation: original,
      version: "test-grant",
      library: "lib." + epoch,
    });
    grant = "renewed";
    vi.resetModules();
    server = await loadClient();
    await server.connect();
    await expect(send()).rejects.toThrow("待核对");
    await expect(send(true)).rejects.toThrow("待核对");
    expect(posts).toEqual([{ operation: original, grant: "test-grant" }]);
    expect(reads).toEqual(
      Array(2).fill(
        "/api/v1/operations/" + original + "?library_epoch=" + epoch,
      ),
    );
    expect(sessionStorage.getItem(key)).toBe(saved);
    expect(confirm).toHaveBeenCalledTimes(1);
    await expect(send(true)).rejects.toThrow("待核对");
    expect(posts).toHaveLength(1);
    expect(sessionStorage.getItem(key)).toBe(saved);
    committed = true;
    const result = await send();
    expect((await server.waitAI(result.request_id)).id).toBe("known");
    expect(sessionStorage.getItem(key)).toBeNull();
    expect(posts).toHaveLength(1);
    expect(confirm).toHaveBeenCalledTimes(1);
    expect(reads).toEqual(
      Array(4).fill(
        "/api/v1/operations/" + original + "?library_epoch=" + epoch,
      ),
    );
  } finally {
    vi.unstubAllGlobals();
  }
});

it.each([
  ["/ai/questions", "request_id"],
  ["/ai/organization/batches", "id"],
])("sends the exact previewed inputs once and recovers only matching %s receipts", async (path, field) => {
  const key = "pending-" + field;
  const payload = { note_ids: ["a", "b"], values: { x: 1 } };
  const original = vi.mocked(fetch).getMockImplementation()!;
  const posts: Record<string, unknown>[] = [];
  const result = { [field]: "received" };
  vi.mocked(fetch).mockImplementation(async (url, options) => {
    if (String(url).includes("/operations/"))
      return Response.json({ data: { state: "committed", result } });
    const preview = String(url).endsWith("/ai/scope-preview");
    if (preview || String(url).endsWith(path)) {
      posts.push(JSON.parse(String(options?.body)));
      return Response.json({
        data: preview ? { confirmation: "proof", expires: 123, previews: [{}] } : result,
      });
    }
    return original(url, options);
  });
  const request = await server.prepareAI(key, payload, path);
  payload.values.x = 2;
  payload.note_ids.pop();
  expect(await request.send()).toEqual(result);
  expect(posts).toHaveLength(2);
  expect(posts[0]).toMatchObject({ note_ids: ["a", "b"], values: { x: 1 } });
  expect(posts[1]).toEqual({ ...posts[0], confirmation: "proof", expires: 123 });
  expect(sessionStorage.getItem(key)).toBeNull();
  const other = { operation: "unrelated", library: "lib." + epoch };
  sessionStorage.setItem(key, JSON.stringify([
    { ...other, operation: posts[0].operation_id },
    other,
  ]));
  const recovered = await server.prepareAI(key, payload, path);
  expect(recovered.preview).toBeNull();
  expect(await recovered.send()).toEqual(result);
  expect(sessionStorage.getItem(key)).toBe(JSON.stringify([other]));
  expect(posts).toHaveLength(2);
});

it("keeps legacy bare question IDs query-only even with a renewed session", async () => {
  const path = "/ai/questions",
    body = { question: "legacy" };
  const key = "gulunote.request." + JSON.stringify([epoch, path, "old", body]);
  sessionStorage.setItem(key, "original-id");
  calls = [];
  await expect(server.writeRecoverable(path, body, "old")).rejects.toThrow(
    "待核对",
  );
  expect(calls.map((c) => c.path)).toEqual([
    "/bootstrap",
    "/operations/original-id",
  ]);
  expect(sessionStorage.getItem(key)).toBe("original-id");
});

it("does not automatically replay questions after CSRF renewal or a permission change at dispatch", async () => {
  const send = () =>
    server.writeRecoverable("/ai/questions", { question: "renew" }, "chat");
  vi.stubGlobal("window", { confirm: () => true });
  const base = fetch;
  const posts: string[] = [];
  let renew = false;
  vi.stubGlobal("fetch", async (url: string, options: RequestInit = {}) => {
    if (url.endsWith("/ai/scope-preview"))
      return Response.json({
        data: { confirmation: "proof", expires: 123, previews: [{}] },
      });
    if (url.endsWith("/ai/questions")) {
      posts.push(JSON.parse(String(options.body)).operation_id);
      return Response.json(
        { error: { code: "CSRF_FAILED", message: "expired" } },
        { status: 403 },
      );
    }
    if (renew && url.endsWith("/bootstrap"))
      return Response.json({
        data: {
          library_id: "lib",
          library_epoch: epoch,
          authorization_version: "1",
          capabilities: { ai: true, feature_state: { version: "next" } },
        },
      });
    return base(url, options);
  });
  await expect(send()).rejects.toThrow("expired");
  renew = true;
  await expect(send()).rejects.toThrow("权限已变化");
  expect(posts).toHaveLength(1);
});

async function settingRace(stage: "preview" | "batch", loseSecond = false) {
  const settings = await import("../src/data/settings");
  const previous = (await server.loadServer()).preferences;
  const key = settings.settingsKey(previous.settingsScope!, "editor");
  const values = { ...previous, historyLimit: 5 };
  const persisted: Record<string, string> = {};
  vi.stubGlobal(
    "localStorage",
    Object.defineProperties(persisted, {
      getItem: { value: (k: string) => persisted[k] ?? null },
      setItem: {
        value: (k: string, v: string) => {
          persisted[k] = v;
        },
      },
      removeItem: {
        value: (k: string) => {
          delete persisted[k];
        },
      },
    }),
  );
  const confirm = vi.fn(() => true);
  vi.stubGlobal("window", { confirm });
  let rev = "0";
  const requests: { path: string; id: string; limit: number }[] = [];
  const preview = {
    previous: { version_limit: 20 },
    history: {},
    confirmed: ["settings", "history"],
    expires: 123,
    edit_token: "private",
  };
  let release!: (status: number) => void;
  const base = globalThis.fetch;
  vi.stubGlobal("fetch", async (url: string, options: RequestInit = {}) => {
    if (url.endsWith("/bootstrap"))
      return Response.json({
        data: {
          library_id: "lib",
          library_epoch: epoch,
          authorization_version: "1",
          capabilities: {
            management: true,
            settings_batch_v1: true,
            feature_state: { revision: rev },
          },
        },
      });
    if (url.includes("/operations/")) return base(url, options);
    const body = JSON.parse(String(options.body));
    const path = url.split("/").at(-1)!;
    const limit = body.changes[0].value;
    requests.push({ path, id: body.operation_id, limit });
    if (loseSecond && limit === 8 && path === "batch")
      throw new TypeError("lost");
    if (path === stage && limit === 5)
      return new Promise<Response>((resolve) => {
        release = (status) =>
          resolve(
            Response.json(
              status === 200
                ? { data: stage === "preview" ? preview : { job_ids: [] } }
                : { error: { message: "old " + status } },
              { status },
            ),
          );
      });
    return Response.json({
      data: path === "preview" ? preview : { job_ids: [] },
    });
  });
  const result = settings.saveSettings(values, previous, {}, "editor");
  await vi.waitFor(() => expect(release).toBeTypeOf("function"));
  const id = requests[0].id;
  const newer = async () => {
    rev = "2";
    await server.connect();
    const current = { ...previous, settingsRevision: rev, historyLimit: 12 };
    const input = { ...current, historyLimit: 8 };
    const draft = settings.editSettings(key, input);
    return { current, input, draft };
  };
  return {
    settings,
    previous,
    values,
    key,
    confirm,
    requests,
    result,
    release,
    id,
    newer,
  };
}

it.each([422, 200, 503])(
  "separates a late settings %i from a newer form even after reload",
  async (status) => {
    try {
      const { settings, key, confirm, requests, result, release, id, newer } =
        await settingRace("batch");
      const original = settings.pendingSettings(key)!;
      const { current, input, draft } = await newer();
      expect(original.operation).toBe(id);
      expect(draft?.generation).not.toBe(original.generation);
      release(status);
      await expect(result).rejects.toBeInstanceOf(settings.SupersededSettings);
      vi.resetModules();
      const reloaded = await import("../src/data/settings");
      expect(reloaded.pendingSettings(key)).toEqual(draft);
      expect(draft?.values).toEqual(input);
      expect(current).toMatchObject({
        settingsRevision: "2",
        historyLimit: 12,
      });
      const [archive] = reloaded.settingsHistory(key);
      expect(archive.attempt).toBe(id);
      expect(archive.values.historyLimit).toBe(5);
      expect(archive.reason).toContain(
        status === 200 ? "已提交" : status === 422 ? "old 422" : "待核对",
      );
      expect(archive.operation).toBe(status === 503 ? id : undefined);
      expect(JSON.stringify(localStorage)).not.toContain("private");
      expect(confirm).toHaveBeenCalledTimes(2);
      expect(requests).toEqual(
        ["preview", "batch"].map((path) => ({ path, id, limit: 5 })),
      );
      if (status === 503) {
        expect(await reloaded.checkSettings(current.settingsScope!, id)).toBe(
          false,
        );
        expect(calls.at(-1)?.path).toBe("/operations/" + id);
        expect(reloaded.pendingSettings(key)).toEqual(draft);
      }
    } finally {
      vi.unstubAllGlobals();
    }
  },
);

it.each([200, 409, 422, 503])(
  "discards a stale preview %i without confirming or issuing the old batch",
  async (status) => {
    try {
      const { settings, key, confirm, requests, result, release, id, newer } =
        await settingRace("preview");
      const { draft } = await newer();
      release(status);
      await expect(result).rejects.toBeInstanceOf(settings.SupersededSettings);
      expect(settings.pendingSettings(key)).toEqual(draft);
      expect(settings.settingsHistory(key)[0].attempt).toBe(id);
      expect(confirm).not.toHaveBeenCalled();
      expect(requests).toEqual([{ path: "preview", id, limit: 5 }]);
    } finally {
      vi.unstubAllGlobals();
    }
  },
);

it.each([200, 422, 503])(
  "handles a current batch %i using the original operation",
  async (status) => {
    try {
      const { settings, key, confirm, requests, result, release, id, values } =
        await settingRace("batch");
      release(status);
      if (status === 200)
        await expect(result).resolves.toEqual({ job_ids: [] });
      else
        await expect(result).rejects.toThrow(
          status === 422 ? "old 422" : "待核对",
        );
      const stored = settings.pendingSettings(key);
      if (status === 200) expect(stored).toBeUndefined();
      else {
        expect(stored?.values).toEqual(values);
        expect(stored?.attempt).toBe(id);
        expect(stored?.operation).toBe(status === 503 ? id : undefined);
      }
      expect(settings.settingsHistory(key)).toHaveLength(0);
      expect(confirm).toHaveBeenCalledTimes(2);
      expect(requests).toEqual(
        ["preview", "batch"].map((path) => ({ path, id, limit: 5 })),
      );
    } finally {
      vi.unstubAllGlobals();
    }
  },
);

it("cannot replace a newer completed save with the late rejection of an older operation", async () => {
  try {
    const { settings, key, confirm, requests, result, release, id, newer } =
      await settingRace("batch");
    const { current, input } = await newer();
    await settings.saveSettings(
      input,
      current,
      { version_limit: { revision: "2" } },
      "editor",
    );
    const newerId = requests[2].id;
    expect(newerId).not.toBe(id);
    release(422);
    await expect(result).rejects.toBeInstanceOf(settings.SupersededSettings);
    expect(settings.pendingSettings(key)).toBeUndefined();
    expect(settings.settingsHistory(key)[0]).toMatchObject({
      attempt: id,
      reason: "old 422",
    });
    expect(confirm).toHaveBeenCalledTimes(4);
    expect(requests.slice(2)).toEqual(
      ["preview", "batch"].map((path) => ({ path, id: newerId, limit: 8 })),
    );
  } finally {
    vi.unstubAllGlobals();
  }
});

it.each([409, 422, 200, 503])(
  "retains the second unresolved batch when the first returns %i at the same revision",
  async (status) => {
    try {
      const {
        settings,
        key,
        confirm,
        requests,
        result,
        release,
        id,
        previous,
      } = await settingRace("batch", true);
      const first = settings.pendingSettings(key)!;
      await expect(
        settings.saveSettings(
          { ...previous, historyLimit: 8 },
          previous,
          {},
          "editor",
        ),
      ).rejects.toThrow("待核对");
      const second = settings.pendingSettings(key)!;
      expect(second.operation).toBe(requests[3].id);
      expect(second.operation).not.toBe(id);
      expect(second.values.historyLimit).toBe(8);
      release(status);
      await expect(result).rejects.toBeInstanceOf(settings.SupersededSettings);
      vi.resetModules();
      const saved = await import("../src/data/settings");
      expect(saved.pendingSettings(key)).toEqual(second);
      const old = saved.settingsHistory(key)[0];
      expect(old.attempt).toBe(first.operation);
      expect(old.operation).toBe(status === 503 ? id : undefined);
      expect(confirm).toHaveBeenCalledTimes(4);
      expect(requests.map((x) => [x.path, x.limit])).toEqual([
        ["preview", 5],
        ["batch", 5],
        ["preview", 8],
        ["batch", 8],
      ]);
      if (status === 503) {
        const scope = previous.settingsScope!;
        const paths: string[] = [];
        const base = fetch;
        vi.stubGlobal("fetch", async (url: string, o?: RequestInit) => {
          if (!url.includes("/operations/")) return base(url, o);
          paths.push(url);
          return Response.json({ data: { state: "committed" } });
        });
        for (const row of [old, second]) {
          expect(await saved.checkSettings(scope, row.operation!)).toBe(true);
          saved.settleSettings(key, row, "已查到提交回执");
          if (row === old) expect(saved.pendingSettings(key)).toEqual(second);
        }
        expect(paths).toEqual(
          [id, second.operation].map(
            (op) => "/api/v1/operations/" + op + "?library_epoch=" + epoch,
          ),
        );
        expect(saved.pendingSettings(key)).toBeUndefined();
        expect(
          saved.settingsHistory(key).every((x) => x.settled && !x.operation),
        ).toBe(true);
      }
    } finally {
      vi.unstubAllGlobals();
    }
  },
);
it("does not revive an explicitly settled earlier operation or discard a newer generation", async () => {
  try {
    const { settings, key, result, release, newer } =
      await settingRace("batch");
    const first = settings.pendingSettings(key)!;
    const { draft } = await newer();
    expect(settings.settleSettings(key, first, "已查到提交回执")).toBe(false);
    release(503);
    await expect(result).rejects.toBeInstanceOf(settings.SupersededSettings);
    expect(settings.settingsHistory(key)[0].operation).toBeUndefined();
    expect(settings.pendingSettings(key)).toEqual(draft);
    expect(
      settings.settleSettings(
        key,
        { ...draft!, generation: "outdated" },
        "放弃",
      ),
    ).toBe(false);
    expect(settings.pendingSettings(key)).toEqual(draft);
  } finally {
    vi.unstubAllGlobals();
  }
});

it.each([false, true])(
  "merges only changed device keys after a delayed library commit, overlapping font %s",
  async (editFont) => {
    const base = fetch;
    const previous = (await server.loadServer()).preferences;
    let release!: () => void;
    let committed = false;
    const confirm = vi.fn(() => true);
    vi.stubGlobal("window", { confirm });
    try {
      vi.stubGlobal("fetch", async (url: string, o: RequestInit = {}) => {
        if (url.endsWith("/bootstrap")) {
          const data = (await (await base(url, o)).json()).data;
          data.capabilities.settings_batch_v1 = true;
          data.capabilities.feature_state.revision = committed ? "1" : "0";
          return Response.json({ data });
        }
        if (url.endsWith("/settings") && committed) {
          const data = (await (await base(url, o)).json()).data;
          data.version_limit = { value: 5, revision: "1" };
          return Response.json({ data });
        }
        if (url.endsWith("/preview"))
          return Response.json({
            data: {
              previous: { version_limit: 20 },
              history: {},
              confirmed: ["settings", "history"],
            },
          });
        if (url.endsWith("/batch")) {
          await new Promise<void>((r) => {
            release = r;
          });
          committed = true;
          return Response.json({ data: { job_ids: [] } });
        }
        return base(url, o);
      });
      const a = server.executeServer({
        type: "preferences",
        form: "editor",
        preferences: {
          ...previous,
          historyLimit: 5,
          ...(editFont ? { fontSize: 20, footnotes: true } : {}),
        },
      });
      await vi.waitFor(() => expect(release).toBeTypeOf("function"));
      vi.resetModules();
      const b = await loadClient();
      const p = (await b.loadServer()).preferences;
      const saved = await b.executeServer({
        type: "preferences",
        form: "appearance",
        preferences: { ...p, fontSize: 23, readingWidth: 820 },
      });
      expect(saved.preferences.fontSize).toBe(23);
      release();
      const result = await a;
      const expected = {
        historyLimit: 5,
        settingsRevision: "1",
        fontSize: 23,
        readingWidth: 820,
        footnotes: editFont,
      };
      expect(result.preferences).toMatchObject(expected);
      expect(confirm).toHaveBeenCalledTimes(2);
      vi.resetModules();
      const after = await loadClient();
      expect((await after.loadServer()).preferences).toMatchObject(expected);
    } finally {
      vi.unstubAllGlobals();
    }
  },
);

it("does not overwrite a newer device version after the value returns to its original size", async () => {
  const { readDevice, mergeDevice } = await import(
    "../src/data/device-settings"
  );
  const first = (await server.loadServer()).preferences;
  await mergeDevice({ ...first, fontSize: 23 }, first);
  const second = { ...first, ...(await readDevice()) };
  await mergeDevice({ ...second, fontSize: 16 }, second);
  expect(await mergeDevice({ ...first, fontSize: 18 }, first)).toEqual([
    "fontSize",
  ]);
  expect(await readDevice()).toMatchObject({
    fontSize: 16,
    deviceOrigin: { versions: { fontSize: 2 } },
  });
});

it("keeps the second unknown operation when the first preview conflicts", async () => {
  try {
    const { settings, key, previous, confirm, requests, result, release, id } =
      await settingRace("preview", true);
    await expect(
      settings.saveSettings(
        { ...previous, historyLimit: 8 },
        previous,
        {},
        "editor",
      ),
    ).rejects.toThrow("待核对");
    const second = settings.pendingSettings(key)!;
    release(409);
    await expect(result).rejects.toBeInstanceOf(settings.SupersededSettings);
    vi.resetModules();
    const reloaded = await import("../src/data/settings");
    expect(reloaded.pendingSettings(key)).toEqual(second);
    expect(second.operation).toBe(requests[2].id);
    expect(second.values.historyLimit).toBe(8);
    expect(reloaded.settingsHistory(key)[0].attempt).toBe(id);
    expect(confirm).toHaveBeenCalledTimes(2);
    expect(requests.map((x) => [x.path, x.limit])).toEqual([
      ["preview", 5],
      ["preview", 8],
      ["batch", 8],
    ]);
  } finally {
    vi.unstubAllGlobals();
  }
});

it.each(["cancel", "submit", "empty", "unsupported", "unknown"])(
  "previews current quota separately and submits only after explicit confirmation: %s",
  async (mode) => {
    try {
      const x = await import("../src/data/settings");
      const p = (await server.loadServer()).preferences;
      const scope = p.settingsScope!;
      const editor = x.settingsKey(scope, "editor");
      const key = x.settingsKey(scope, "history");
      localStorage.setItem(
        editor,
        JSON.stringify({ values: { ...p, historyLimit: 8 }, reason: "draft" }),
      );
      const confirm = vi.fn(() => mode !== "cancel");
      vi.stubGlobal("window", { confirm });
      const requests: any[] = [];
      let query = "";
      vi.stubGlobal("fetch", async (url: string, o: RequestInit = {}) => {
        if (url.endsWith("/bootstrap"))
          return Response.json({
            data: {
              library_id: "lib",
              library_epoch: epoch,
              authorization_version: "1",
              capabilities: {
                management: true,
                settings_batch_v1: true,
                feature_state: { revision: "7" },
              },
            },
          });
        if (url.endsWith("/settings"))
          return Response.json({
            data: { version_limit: { value: 1, revision: "3" } },
          });
        if (url.includes("/operations/")) {
          query = url;
          return Response.json({ data: { state: "committed" } });
        }
        const body = JSON.parse(String(o.body));
        requests.push([url.split("/").at(-1), body]);
        if (url.endsWith("/preview"))
          return Response.json({
            data: {
              history_only: mode === "unsupported" ? undefined : true,
              previous: { version_limit: 1 },
              confirmed: ["settings", "history"],
              history: {
                n: {
                  protected: ["p"],
                  remove: mode === "empty" ? [] : ["a", "b"],
                },
              },
              edit_token: "fresh",
              expires: 123,
            },
          });
        expect(confirm).toHaveBeenCalledTimes(1);
        if (mode === "unknown") throw Error("lost");
        return Response.json({ data: { job_ids: ["prune"] } });
      });
      if (mode === "unsupported")
        await expect(x.reviewHistory(scope)).rejects.toThrow("无法确认");
      else if (mode === "unknown") {
        await expect(x.reviewHistory(scope)).rejects.toThrow("待核对");
        expect(x.pendingSettings(key)?.operation).toBe(
          requests[0][1].operation_id,
        );
        expect(await x.reviewHistory(scope)).toContain("回执");
        expect(query).toContain(requests[0][1].operation_id);
      } else
        expect(await x.reviewHistory(scope)).toContain(
          mode === "cancel" ? "已取消" : mode === "empty" ? "没有" : "已提交",
        );
      const submit = mode === "submit" || mode === "unknown";
      expect(requests.map((r) => r[0])).toEqual(
        submit ? ["preview", "batch"] : ["preview"],
      );
      const preview = requests[0][1];
      expect(preview.expected_revision).toBe("7");
      expect(preview.changes).toEqual([
        { key: "version_limit", value: 1, expected_revision: "3" },
      ]);
      expect(confirm).toHaveBeenCalledTimes(
        mode === "empty" || mode === "unsupported" ? 0 : 1,
      );
      if (submit) {
        expect(confirm).toHaveBeenCalledWith(
          expect.stringContaining("永久清理 2 个历史版本，保护 1 个"),
        );
        expect(requests[1][1]).toEqual({
          ...preview,
          edit_token: "fresh",
          expires: 123,
          confirmed: ["settings", "history"],
        });
      }
      expect(x.pendingSettings(key)?.operation).toBeUndefined();
      expect(x.pendingSettings(editor)?.values.historyLimit).toBe(8);
      localStorage.removeItem(editor);
      localStorage.removeItem(key);
    } finally {
      vi.unstubAllGlobals();
    }
  },
);

it.each([403, 410])(
  "blocks cached opens after %i until a fresh online read of this ID and scope",
  async (status) => {
    try {
      const data = await server.loadServer();
      const n = data.notes[0];
      n.cached = true;
      const { checkNote } = await import("../src/components/WorkspaceRoute");
      const db = await (await import("../src/data/note-cache")).local;
      await db.put("drafts", { body: "independent" }, n.id);
      const detail = {
        ...note,
        library_id: "lib",
        library_epoch: epoch,
        authorization_version: "1",
        edit_token: "ok",
      };
      const base = fetch;
      let read = async (): Promise<Response> => {
        throw new TypeError("offline");
      };
      vi.stubGlobal("fetch", (url: string, o?: RequestInit) =>
        url.endsWith("/notes/" + n.id) ? read() : base(url, o),
      );
      const open = () => checkNote(n.id, data, false);
      const unavailable = read;
      await open();
      let release!: (r: Response) => void;
      read = () =>
        new Promise<Response>((r) => {
          release = r;
        });
      const late = open();
      await vi.waitFor(() => expect(release).toBeTypeOf("function"));
      read = async () =>
        Response.json({ error: { message: "no" } }, { status });
      await expect(open()).rejects.toThrow("no");
      // 另一页写回迟到的正文和目录快照，重载沿用同一份 IndexedDB。
      vi.resetModules();
      const other = await import("../src/data/note-cache");
      await other.rememberBodies(data, epoch);
      await other.rememberBodies(
        { notes: [], assets: [], versions: [] },
        epoch,
        { data },
      );
      const reloaded = await loadClient();
      await reloaded.connect();
      const retry = await import("../src/components/WorkspaceRoute");
      release(Response.json({ data: detail }));
      await expect(late).rejects.toThrow("重新核对");
      read = unavailable;
      await expect(open()).rejects.toThrow();
      await expect(
        retry.checkNote(n.id, (await other.migrateCache()).data, false),
      ).rejects.toThrow();
      epoch = "epoch-b";
      await server.connect();
      await open();
      epoch = "epoch-a";
      await server.connect();
      read = async () =>
        Response.json({ data: { ...detail, authorization_version: "2" } });
      await expect(open()).rejects.toThrow();
      read = unavailable;
      await expect(open()).rejects.toThrow();
      read = async () => Response.json({ data: detail });
      await open();
      read = unavailable;
      await open();
      expect(await db.get("drafts", n.id)).toEqual({ body: "independent" });
    } finally {
      vi.unstubAllGlobals();
    }
  },
);

const restoreScenarios = [
  "expired",
  "header",
  "empty",
  "pending-csrf",
  "moved",
  "revision",
  "member",
  "denied",
  "receipt",
  "lost",
  "epoch",
  "library",
  "management",
  "permission",
];
it.each(
  restoreScenarios.flatMap((mode) =>
    (["note", "folder"] as const).flatMap((kind) =>
      [true, false].map((fromLink) => ({ kind, mode, fromLink })),
    ),
  ),
)(
  "$kind restore (link $fromLink) requires fresh consent after a rejection and never replays an uncertain result: $mode",
  async ({ mode, kind, fromLink }) => {
    try {
      await server.connect();
      const { restoreFromLink } = await import("../src/pages/Trash");
      const base = fetch,
        scope = server.recoveryScope();
      const group = { kind, id: kind === "folder" ? "folder-1" : note.id };
      const db = await (await import("../src/data/note-cache")).local;
      const member = fromLink ? note.id : null;
      const key = [
        "restore-from-link",
        server.libraryScope(),
        member ?? "root:" + kind + ":" + group.id,
      ];
      let lookups = 0;
      await db.put("drafts", { body: "independent" }, note.id);
      const reads: string[] = [];
      const lost = ["lost", "empty", "pending-csrf", "receipt"].includes(mode);
      const item = {
        ...group,
        library_id: "lib",
        library_epoch: epoch,
        title: "name",
        revision: "2",
        trashed_at: "",
      };
      const posts: any[] = [],
        queries: string[] = [];
      let committed = mode === "receipt";
      vi.stubGlobal("fetch", async (url: string, o: RequestInit = {}) => {
        const changed = posts.length > 0;
        if (changed) reads.push(url.split("?")[0].split("/").at(-1)!);
        if (url.endsWith("/bootstrap")) {
          const b = (await (await base(url, o)).json()).data;
          if (mode === "expired") b.csrf_token = "fresh";
          if (mode === "permission") b.authorization_version = "2";
          if (mode === "management") b.capabilities.management = false;
          if (mode === "library") b.library_id = "other";
          if (mode === "epoch") b.library_epoch = "new";
          return Response.json({ data: b });
        }
        if (url.includes("/trash?")) lookups++;
        if (url.includes("/trash?"))
          return Response.json({
            data: {
              group:
                changed && mode === "member"
                  ? null
                  : changed && mode === "moved"
                    ? { ...group, id: "other" }
                    : group,
            },
          });
        if (url.endsWith("/trash"))
          return Response.json({
            data: {
              items:
                changed && mode === "member"
                  ? []
                  : [
                      {
                        ...item,
                        id: changed && mode === "moved" ? "moved" : item.id,
                        revision: changed && mode === "revision" ? "3" : "2",
                      },
                    ],
            },
          });
        if (url.includes("/operations/")) {
          queries.push(url);
          if (!committed && mode === "empty")
            return Response.json({ data: {} });
          if (!committed && mode === "pending-csrf")
            return Response.json(
              { error: { code: "CSRF_FAILED", message: "reject" } },
              { status: 403 },
            );
          return Response.json({
            data: committed
              ? {
                  state: "committed",
                  result: { id: group.id, restored: true },
                }
              : { state: "unknown" },
          });
        }
        if (url.endsWith("/restore")) {
          posts.push(JSON.parse(String(o.body)));
          if (lost) throw new TypeError("network");
          if (!changed)
            return Response.json(
              {
                error: {
                  code: mode === "denied" ? "FORBIDDEN" : "CSRF_FAILED",
                  message: "reject",
                },
              },
              { status: 403 },
            );
          return Response.json({ data: { id: group.id, restored: true } });
        }
        throw Error("unexpected " + url);
      });
      const reviewed = await restoreFromLink(
        member,
        scope,
        group,
        () => true,
        null,
      );
      expect(reviewed).toMatchObject({
        authorizationVersion: "1",
        noteId: member,
      });
      const attempt = (destination = "selected") =>
        restoreFromLink(
          member,
          scope,
          group,
          () => true,
          reviewed,
          async (submit) => {
            const result = await submit!(
              "/trash/" + kind + "/" + group.id + "/restore",
              {
                expected_revision: "2",
                target_folder_id: destination,
              },
            );
            expect(result).toEqual({ id: group.id, restored: true });
          },
        );
      const refused = mode === "expired" || mode === "header";
      if (refused) {
        expect(await attempt()).toEqual(reviewed);
        expect(posts).toHaveLength(1);
        expect(reads).toEqual([
          "bootstrap",
          posts[0].operation_id,
          ...(fromLink ? ["trash"] : []),
          "trash",
        ]);
        expect(await db.get("state", key)).toBeUndefined();
        // 用户再次确认才提交新的选项和操作号。
        expect(await attempt("another")).toBeNull();
        expect(posts[1].operation_id).not.toBe(posts[0].operation_id);
        expect(posts[1].target_folder_id).toBe("another");
      } else if (mode === "receipt") expect(await attempt()).toBeNull();
      else await expect(attempt()).rejects.toThrow();
      if (lost && mode !== "receipt") {
        const saved = await db.get("state", key);
        expect(saved.operation).toBe(posts[0].operation_id);
        // 换入口也只能查原号。
        await expect(
          restoreFromLink(
            fromLink ? null : note.id,
            scope,
            group,
            () => true,
            null,
          ),
        ).rejects.toThrow();
        expect(await db.get("state", key)).toEqual(saved);
        committed = true;
        expect(await attempt()).toBeNull();
      }
      if (!fromLink) expect(lookups).toBe(0);
      expect(posts).toHaveLength(refused ? 2 : 1);
      for (const post of posts) expect(post.authorization_version).toBe("1");
      expect(await db.get("state", key)).toBeUndefined();
      expect(await db.get("drafts", note.id)).toEqual({
        body: "independent",
      });
      expect(queries).toEqual(
        Array(
          lost && mode !== "receipt"
            ? 3
            : [
                  "epoch",
                  "library",
                  "permission",
                  "management",
                  "denied",
                ].includes(mode)
              ? 0
              : 1,
        ).fill(
          "/api/v1/operations/" +
            posts[0].operation_id +
            "?library_epoch=" +
            epoch,
        ),
      );
    } finally {
      vi.unstubAllGlobals();
    }
  },
);

it.each(["note", "folder"] as const)(
  "uses the %s restore dialog's verified grant, including zero, only on new commands",
  async (kind) => {
    try {
      const { restoreFromLink } = await import("../src/pages/Trash");
      const group = { kind, id: kind === "note" ? note.id : "folder-1" };
      const row = {
        ...group,
        library_id: "lib",
        library_epoch: epoch,
        title: "name",
        revision: "2",
        trashed_at: "",
      };
      let version: unknown;
      const base = fetch;
      const posts: any[] = [],
        receipts: string[] = [];
      vi.stubGlobal("fetch", async (url: string, o: RequestInit = {}) => {
        if (url.endsWith("/bootstrap")) {
          const data = (await (await base(url, o)).json()).data;
          data.authorization_version = version;
          return Response.json({ data });
        }
        if (url.includes("/trash?")) return Response.json({ data: { group } });
        if (url.endsWith("/trash"))
          return Response.json({ data: { items: [row] } });
        if (url.includes("/operations/")) {
          receipts.push(url);
          return Response.json({ data: { state: "unknown" } });
        }
        if (url.endsWith("/restore")) {
          const b = JSON.parse(String(o.body));
          posts.push(b);
          if (b.authorization_version === "0")
            return Response.json(
              { error: { code: "AUTHORIZATION_CHANGED", message: "review" } },
              { status: 403 },
            );
          return Response.json({ data: { id: group.id, restored: true } });
        }
        throw Error(url);
      });
      const open = () =>
        restoreFromLink(
          note.id,
          server.recoveryScope(),
          group,
          () => true,
          null,
        );
      const submit = (item: Awaited<ReturnType<typeof open>>) =>
        restoreFromLink(
          note.id,
          server.recoveryScope(),
          group,
          () => true,
          item,
          async (send) => {
            await send!("/trash/" + kind + "/" + group.id + "/restore", {
              expected_revision: "2",
            });
          },
        );
      for (version of [undefined, null, "", 0, "-1", "18446744073709551616"]) {
        await server.connect();
        await expect(open()).rejects.toThrow();
      }
      version = "0";
      await server.connect();
      const old = await open();
      expect(posts).toHaveLength(0);
      version = "1";
      await expect(submit(old)).rejects.toMatchObject({
        status: 403,
        code: "AUTHORIZATION_CHANGED",
      });
      expect(posts[0].authorization_version).toBe("0");
      expect(server.getAuthorizationVersion()).toBe("1");
      await expect(submit(old)).rejects.toThrow();
      expect(posts).toHaveLength(1);
      const fresh = await open();
      expect(await submit(fresh)).toBeNull();
      expect(posts[1].authorization_version).toBe("1");
      expect(posts[1].operation_id).not.toBe(posts[0].operation_id);
      const db = await (await import("../src/data/note-cache")).local;
      const key = ["restore-from-link", server.libraryScope(), note.id];
      const previous = { operation: "legacy", groupId: group.id };
      await db.put("state", previous, key);
      await expect(submit(fresh)).rejects.toThrow();
      expect(receipts).toEqual([
        "/api/v1/operations/legacy?library_epoch=" + epoch,
      ]);
      expect(await db.get("state", key)).toEqual(previous);
      expect(posts).toHaveLength(2);
    } finally {
      vi.unstubAllGlobals();
    }
  },
);

it("批量应用整理建议前重新核对权限并随请求发送版本", async () => {
  await server.connect();
  const baseFetch = globalThis.fetch;
  const path = "/ai/organization/apply";
  const transport = vi.fn(async (url: string, options: RequestInit) => {
    if (!url.endsWith(path)) return baseFetch(url, options);
    expect(new Headers(options.headers).get("X-Feature-Version")).toBe("test-grant");
    return Response.json({ data: { items: {} } });
  });
  vi.stubGlobal("fetch", transport);
  try {
    await server.write(path, { items: {} });
    expect(transport.mock.calls.map(([url]) => url)).toEqual([
      "/api/v1/bootstrap",
      "/api/v1" + path,
    ]);
  } finally {
    vi.unstubAllGlobals();
  }
});

it("binds local Codex status polling to the current AI permission without replaying login", async () => {
  await server.connect();
  const transport = vi.fn(async (_url: string, _options: RequestInit) =>
    Response.json({ data: { authenticated: false } }),
  );
  vi.stubGlobal("fetch", transport);
  try {
    await server.api("/providers/mock/codex/status");
    expect(transport).toHaveBeenCalledTimes(1);
    const [, options] = transport.mock.calls[0];
    const headers = new Headers(options.headers);
    expect(headers.get("X-Feature-Version")).toBe("test-grant");
    expect(headers.has("X-Confirm-Login")).toBe(false);
  } finally {
    vi.unstubAllGlobals();
  }
});

it.each(["browser", "device"] as const)(
  "requires a fresh explicit local confirmation for %s login",
  async (method) => {
    try {
      await server.connect();
      const base = fetch;
      const requests: any[] = [];
      const confirm = vi.fn(() => false);
      vi.stubGlobal("window", { confirm });
      let changed = false;
      vi.stubGlobal("fetch", async (url: string, o: RequestInit = {}) => {
        if (url.endsWith("/bootstrap")) {
          const b = (await (await base(url, o)).json()).data;
          if (changed) b.capabilities.feature_state.version = "renewed";
          return Response.json({ data: b });
        }
        requests.push({
          url,
          method: o.method,
          headers: new Headers(o.headers),
          body: JSON.parse(String(o.body)),
        });
        return Response.json({ data: { state: "pending" } });
      });
      const provider = { id: "mock", revision: "1" };
      expect(await server.confirmCodexLogin(method)).toBeNull();
      expect(requests).toHaveLength(0);
      confirm.mockReturnValue(true);
      const login = (await server.confirmCodexLogin(method))!;
      expect(await login(provider)).toEqual({ state: "pending" });
      await expect(login(provider)).rejects.toThrow("重新确认");
      const stale = (await server.confirmCodexLogin(method))!;
      changed = true;
      await expect(stale(provider)).rejects.toThrow("权限");
      expect(requests).toHaveLength(1);
      const [r] = requests;
      expect(r.url).toBe("/api/v1/providers/mock/codex/login");
      expect(r.method).toBe("POST");
      expect(r.headers.get("X-Confirm-Login")).toBe("mock");
      expect(r.headers.get("X-Feature-Version")).toBe("test-grant");
      expect(r.headers.get("X-CSRF-Token")).toBe("token");
      expect(r.body).toEqual({
        method,
        expected_revision: "1",
        library_epoch: epoch,
        operation_id: expect.any(String),
      });
      expect(confirm).toHaveBeenCalledTimes(3);
    } finally {
      vi.unstubAllGlobals();
    }
  },
);

it.each(["note", "folder"] as const)(
  "checks the exact legacy %s receipt after its root leaves the trash without submitting anything",
  async (kind) => {
    try {
      await server.connect();
      const { unlistedRestores, checkStoredRestore } = await import(
        "../src/pages/Trash"
      );
      const db = await (await import("../src/data/note-cache")).local;
      const library = server.libraryScope();
      const key = ["restore-from-link", library, note.id];
      const groupId = kind === "note" ? note.id : "folder-1";
      const pending = { operation: "legacy", groupId };
      const otherKey = ["restore-from-link", library, "another"];
      const differentEpoch = ["restore-from-link", "lib.epoch-b", note.id];
      const other = { ...pending, operation: "other" };
      await db.put("state", pending, key);
      await db.put("state", other, otherKey);
      await db.put("state", pending, differentEpoch);
      const row = {
        id: groupId,
        kind,
        revision: "2",
        title: "private",
        trashed_at: "",
        library_id: "lib",
        library_epoch: epoch,
      };
      expect(await unlistedRestores([row])).toEqual([]);
      const entries = await unlistedRestores([]);
      expect(entries).toHaveLength(2);
      const selected = entries.find(
        (e) => e.pending.operation === pending.operation,
      )!;
      expect(selected.key).toEqual(key);
      expect(selected.pending).toEqual(pending);
      const committed = {
        state: "committed",
        status: 200,
        result: { restored: true, id: groupId },
      };
      const base = fetch,
        gets: string[] = [];
      let reply: unknown = committed,
        live = true;
      let duringGet = async () => {};
      vi.stubGlobal("fetch", async (url: string, o: RequestInit = {}) => {
        if (url.endsWith("/bootstrap")) return base(url, o);
        gets.push((o.method ?? "GET") + " " + url);
        await duringGet();
        if (reply === 403)
          return Response.json(
            { error: { code: "FORBIDDEN" } },
            { status: 403 },
          );
        return Response.json({ data: reply });
      });
      const check = () => checkStoredRestore(selected, () => live);
      for (reply of [
        { state: "unknown" },
        {},
        403,
        { ...committed, status: 410 },
        { ...committed, result: { restored: false, id: groupId } },
        { ...committed, result: { restored: true, id: "other" } },
      ]) {
        await expect(check()).rejects.toThrow();
        expect(await db.get("state", key)).toEqual(pending);
      }
      reply = committed;
      duringGet = async () => {
        live = false;
      };
      await expect(check()).rejects.toThrow();
      expect(await db.get("state", key)).toEqual(pending);
      live = true;
      for (const replacement of [
        other,
        { ...pending, groupId: "replaced" },
        { ...pending, kind },
      ]) {
        duringGet = async () => {
          await db.put("state", replacement, key);
        };
        await expect(check()).rejects.toThrow();
        expect(await db.get("state", key)).toEqual(replacement);
        await db.put("state", pending, key);
      }
      duringGet = async () => {
        epoch = "epoch-b";
        await server.connect();
      };
      await expect(check()).rejects.toThrow();
      expect(await db.get("state", key)).toEqual(pending);
      await expect(check()).rejects.toThrow();
      epoch = "epoch-a";
      await server.connect();
      duringGet = async () => {};
      await check();
      expect(await db.get("state", key)).toBeUndefined();
      expect(await db.get("state", otherKey)).toEqual(other);
      expect(await db.get("state", differentEpoch)).toEqual(pending);
      await expect(check()).rejects.toThrow();
      expect(gets).toEqual(
        Array(12).fill("GET /api/v1/operations/legacy?library_epoch=epoch-a"),
      );
    } finally {
      vi.unstubAllGlobals();
    }
  },
);

it.each(
  (["note", "folder"] as const).flatMap((kind) => [
    { kind, prior: "2", next: "4" },
    { kind, prior: "8", next: "10" },
    { kind, prior: "9007199254740992", next: "9007199254740993" },
  ]),
)(
  "separates $kind recovery rounds $prior to $next only after a strictly newer root read and explicit confirmation",
  async ({ kind, prior, next }) => {
    try {
      await server.connect();
      const { restoreFromLink, checkStoredRestore, unlistedRestores } =
        await import("../src/pages/Trash");
      const db = await (await import("../src/data/note-cache")).local;
      const base = fetch;
      const group = { kind, id: kind === "note" ? note.id : "folder-1" };
      const key = ["restore-from-link", server.libraryScope(), note.id];
      let revision = prior,
        grant = "1",
        member = true,
        answer = "unknown";
      let delayed: (() => Promise<void>) | undefined,
        holdList: (() => Promise<void>) | undefined;
      const persisted: string[] = [];
      const sent: any[] = [],
        queried: string[] = [];
      vi.stubGlobal("fetch", async (url: string, o: RequestInit = {}) => {
        if (url.endsWith("/bootstrap")) {
          const data = (await (await base(url, o)).json()).data;
          return Response.json({
            data: { ...data, authorization_version: grant },
          });
        }
        if (url.includes("/trash?"))
          return Response.json({ data: { group: member ? group : null } });
        if (url.endsWith("/trash")) {
          if (holdList) await holdList();
          return Response.json({
            data: {
              items: [
                { ...group, revision, library_id: "lib", library_epoch: epoch },
              ],
            },
          });
        }
        if (url.includes("/operations/")) {
          queried.push(url);
          if (delayed) await delayed();
          if (answer === "410" || answer === "403")
            return Response.json(
              { error: { code: "hidden" } },
              { status: Number(answer) },
            );
          return Response.json({
            data: { state: answer, result: { id: group.id, restored: true } },
          });
        }
        if (url.endsWith("/restore")) {
          const payload = JSON.parse(String(o.body));
          const stored = (await unlistedRestores([])).find(
            (e) => e.pending.operation === payload.operation_id,
          );
          if (stored?.pending.revision === payload.expected_revision)
            persisted.push(payload.expected_revision);
          sent.push(payload);
          throw new TypeError("lost");
        }
        throw Error(url);
      });
      const open = (link: boolean, list?: string) =>
        restoreFromLink(
          link ? note.id : null,
          server.recoveryScope(),
          group,
          () => true,
          null,
          undefined,
          list,
        );
      const submit = (item: NonNullable<Awaited<ReturnType<typeof open>>>) =>
        restoreFromLink(
          item.noteId,
          server.recoveryScope(),
          group,
          () => true,
          item,
          async (send) => {
            await send("/trash/" + kind + "/" + group.id + "/restore", {
              expected_revision: item.revision,
            });
          },
        );
      const first = (await open(true))!;
      await expect(submit(first)).rejects.toThrow();
      const original = await db.get("state", key);
      expect(original).toMatchObject({
        revision: prior,
        libraryId: "lib",
        libraryEpoch: epoch,
        operation: sent[0].operation_id,
      });
      // 成员缓存前进，只有按组根返回的修订能证明新一轮。
      await db.put(
        "state",
        { [note.id]: { revision: next } },
        "body_index:" + epoch,
      );
      await expect(open(false)).rejects.toThrow();
      await expect(open(true)).rejects.toThrow();
      for (const [stored, current] of [
        ["10", "8"],
        ["10", "10"],
        ["", "10"],
        ["08", "10"],
        ["9007199254740993", "9007199254740992"],
      ]) {
        await db.put("state", { ...original, revision: stored }, key);
        revision = current;
        await expect(open(true)).rejects.toThrow();
      }
      revision = next;
      await db.put(
        "state",
        { kind, groupId: group.id, operation: original.operation },
        key,
      );
      await expect(open(false)).rejects.toThrow();
      await db.put("state", original, key);
      member = false;
      await expect(open(true)).rejects.toThrow();
      member = true;
      await expect(open(false, String(BigInt(next) + 1n))).rejects.toThrow();
      answer = "403";
      await expect(open(false)).rejects.toThrow();
      grant = "2";
      await server.connect();
      answer = "410";
      const fromLink = (await open(true))!;
      answer = "unknown";
      const fromRoot = (await open(false))!;
      for (const candidate of [fromLink, fromRoot])
        expect(candidate).toMatchObject({
          newRound: true,
          revision: next,
          authorizationVersion: "2",
        });
      expect(sent).toHaveLength(1);
      revision = prior;
      await expect(submit(fromLink)).rejects.toThrow();
      expect(sent).toHaveLength(1);
      revision = next;
      const [old] = await unlistedRestores([]);
      let release!: () => void, started!: () => void;
      const waiting = new Promise<void>((r) => {
        started = r;
      });
      delayed = () =>
        new Promise<void>((r) => {
          release = r;
          delayed = undefined;
          started();
        });
      const late = checkStoredRestore(old, () => true);
      await waiting;
      if (prior === "2") {
        // 旧号 GET 和新一轮确认的最后列表都在途，另一入口不能抢先发同一修订。
        let resume!: () => void, reading!: () => void;
        const paused = new Promise<void>((r) => {
          reading = r;
        });
        holdList = () =>
          new Promise<void>((r) => {
            resume = r;
            holdList = undefined;
            reading();
          });
        const submitting = expect(submit(fromLink)).rejects.toThrow();
        await paused;
        await expect(submit(fromRoot)).rejects.toThrow();
        expect(sent).toHaveLength(1);
        resume();
        await submitting;
      } else {
        await Promise.all([
          expect(submit(fromLink)).rejects.toThrow(),
          expect(submit(fromRoot)).rejects.toThrow(),
        ]);
      }
      expect(sent).toHaveLength(2);
      expect(sent[1]).toMatchObject({
        expected_revision: next,
        authorization_version: "2",
      });
      expect(sent[1].operation_id).not.toBe(sent[0].operation_id);
      const both = await unlistedRestores([]);
      expect(both).toHaveLength(2);
      const latest = both.find((r) => r.pending.revision === next)!;
      expect(latest.pending.operation).toBe(sent[1].operation_id);
      await expect(open(false)).rejects.toThrow();
      expect(queried.at(-1)).toContain(sent[1].operation_id);
      if (prior === "2") {
        answer = "410";
        const result = expect(late).rejects.toThrow();
        release();
        await result;
        expect(await unlistedRestores([])).toEqual(both);
        answer = "committed";
        await checkStoredRestore(old, () => true);
      } else {
        answer = "committed";
        release();
        await late;
      }
      expect(persisted).toEqual([prior, next]);
      expect(await unlistedRestores([])).toEqual([latest]);
      await checkStoredRestore(latest, () => true);
      expect(await unlistedRestores([])).toEqual([]);
      expect(sent).toHaveLength(2);
    } finally {
      vi.unstubAllGlobals();
    }
  },
);

it("checks only the original removal receipt without replaying or replacing newer tasks", async () => {
  const { pendingRemovals, matchesRemoval, checkRemoval, taskSelectionBatch } =
    await import("../src/data/tasks");
  const { scope, writes, lose } = mockTasks();
  const data = await server.loadServer();
  const task = data.tasks[0];
  lose(true, true);
  await expect(
    server.executeServer({
      type: "task.patch",
      task,
      remove: ["A"],
      batch: taskSelectionBatch([task]),
    }),
  ).rejects.toThrow("结果未确认");
  const [item] = pendingRemovals(scope, "A");
  expect(item.operationId).toBe(writes[0].body.operation_id);
  expect(pendingRemovals(scope, "B")).toEqual([]);
  expect(pendingRemovals({ ...scope, library_epoch: "other" }, "A")).toEqual(
    [],
  );
  expect(pendingRemovals({ ...scope, library_id: "other" }, "A")).toEqual([]);
  expect(matchesRemoval(item, task)).toBe(true);
  for (const change of [
    { id: "else" },
    { revision: "9" },
    { editToken: "other" },
  ]) {
    expect(matchesRemoval(item, { ...task, ...change })).toBe(false);
  }
  const result = { ...scope, id: task.id, revision: "8", note_ids: ["B", "C"] };
  const committed = { state: "committed", status: 200, result };
  const lookup = vi.fn().mockResolvedValue(committed);
  const current = () => true;
  await expect(checkRemoval(item, lookup, () => false)).rejects.toThrow();
  expect(lookup).not.toHaveBeenCalled();
  lookup.mockResolvedValueOnce({ state: "unknown" });
  expect(await checkRemoval(item, lookup, current)).toBe(false);
  for (const status of [403, 404, 503]) {
    lookup.mockRejectedValueOnce({ status });
    await expect(checkRemoval(item, lookup, current)).rejects.toMatchObject({
      status,
    });
  }
  for (const change of [
    { library_id: "other" },
    { library_epoch: "other" },
    { id: "else" },
    { revision: "9" },
    { note_ids: ["A"] },
  ]) {
    lookup.mockResolvedValueOnce({
      ...committed,
      result: { ...result, ...change },
    });
    await expect(checkRemoval(item, lookup, current)).rejects.toThrow();
  }
  const switched = vi.fn().mockReturnValueOnce(true).mockReturnValue(false);
  await expect(checkRemoval(item, lookup, switched)).rejects.toThrow();
  expect(pendingRemovals(scope, "A")).toEqual([item]);
  const checks = await Promise.allSettled([
    checkRemoval(item, lookup, current),
    checkRemoval(item, lookup, current),
  ]);
  expect(checks.map((r) => r.status)).toEqual(["fulfilled", "rejected"]);
  expect(checks[0]).toMatchObject({ value: true });
  expect(pendingRemovals(scope, "A")).toEqual([]);
  await expect(checkRemoval(item, lookup, current)).rejects.toThrow();
  expect(lookup.mock.calls).toEqual(
    Array(12).fill([
      "/operations/" + item.operationId + "?library_epoch=" + epoch,
    ]),
  );
  expect(writes).toHaveLength(1);
});

it("keeps inverse, mixed and unbatched requests out of original removal checks", async () => {
  const { pendingRemovals, submitTask, taskSelectionBatch } = await import(
    "../src/data/tasks"
  );
  const { scope } = mockTasks();
  const task = (await server.loadServer()).tasks[0];
  const batch = taskSelectionBatch([task]);
  const offline = vi.fn().mockRejectedValue(new TypeError("offline"));
  for (const change of [
    { add: ["A"], batch: taskSelectionBatch([task], undefined, true) },
    { remove: ["A"], fields: { title: "changed" }, batch },
    { remove: ["A", "B"], batch },
    { remove: ["A"] },
  ]) {
    await expect(
      submitTask({ type: "task.patch", task, ...change }, offline),
    ).rejects.toThrow("结果未确认");
    expect(pendingRemovals(scope, "A")).toEqual([]);
  }
});

it("全局提问的预览与确认仅发送全局标识，不沿用原资料或附件，普通提问省略该标识", async () => {
  const original = globalThis.fetch;
  const sent: object[] = [];
  vi.stubGlobal("window", { confirm: () => true });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, options?: RequestInit) => {
      if (url.endsWith("/providers"))
        return Response.json({
          data: { items: [{ id: "one", revision: "3" }] },
        });
      if (url.endsWith("/ai/scope-preview") || url.endsWith("/ai/questions")) {
        const body = JSON.parse(String(options?.body));
        sent.push(body.scope);
        expect(body.session_id).toBeUndefined();
        return Response.json({
          data: url.endsWith("/ai/scope-preview")
            ? { confirmation: "proof", expires: 123, previews: [{}] }
            : { request_id: "request", session_id: "session" },
        });
      }
      if (url.endsWith("/ai/requests/request"))
        return Response.json({
          data: {
            id: "request",
            session_id: "session",
            state: "completed",
            evidence: [],
            result_json: { answer: "完成", citations: [] },
          },
        });
      return original(url, options);
    }),
  );
  await server.askServer(
    "问题",
    ["n"],
    new AbortController().signal,
    undefined,
    true,
    undefined,
    {
      providerId: "one",
      includeGlobal: true,
      exactMaterials: true,
      includeTasks: true,
      taskIds: ["t"],
      projectIds: ["p"],
      pdfIds: ["f"],
      collectionId: "c",
    },
  );
  await server.askServer(
    "问题",
    "all",
    new AbortController().signal,
    undefined,
    false,
    undefined,
    { providerId: "one" },
  );
  const global = { kind: "all", include_global: true };
  const local = { kind: "all", include_archived: false };
  expect(sent).toEqual([global, global, local, local]);

  const notes = ["z", "a", "z"];
  const taskIds = ["t2", "t1", "t2"];
  for (const exactMaterials of [false, true])
    await server.askServer(
      "问题", notes, new AbortController().signal, undefined, true, undefined,
      { providerId: "one", exactMaterials, taskIds, includeTasks: true, pdfIds: ["file"] },
    );
  const ordinary = {
    kind: "selected_notes", note_ids: ["a", "z"], include_archived: true,
    include_tasks: true, task_ids: ["t2", "t1", "t2"], pdf_asset_ids: ["file"],
  };
  const exact = {
    kind: "selected_objects", note_ids: ["a", "z", "z"], include_tasks: true,
    task_ids: ["t1", "t2", "t2"], include_archived: true,
  };
  // Field order participates in the persisted key used to retrieve receipts.
  expect(JSON.stringify(sent.slice(4))).toBe(JSON.stringify([ordinary, ordinary, exact, exact]));
  expect(notes).toEqual(["z", "a", "z"]);
  expect(taskIds).toEqual(["t2", "t1", "t2"]);
});

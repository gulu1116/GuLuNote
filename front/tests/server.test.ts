let openEditor: typeof import("../src/data/edit-session").openEditor;
import { beforeEach, expect, it, vi } from "vitest";
import { IDBFactory } from "fake-indexeddb";
import "fake-indexeddb/auto";

let server: typeof import("../src/data/server");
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
  server = await import("../src/data/server");
  openEditor = (await import("../src/data/edit-session")).openEditor;
  await server.loadServer();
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

it("discovers another writer draft with its identity and requires explicit recovery", async () => {
  await server.draftPut(note.id, "遗留草稿", "新标签页仍可取出");
  vi.resetModules();
  sessionStorage.removeItem("gulunote-writer");
  server = await import("../src/data/server");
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
      libraryEpoch: opened.libraryEpoch,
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
  const second = await import("../src/data/server");
  await second.loadServer();
  await second.draftPut(note.id, "第二页", "第二份未提交草稿");
  const drafts = await second.listDrafts();
  expect(drafts).toHaveLength(2);
  expect(new Set(drafts.map((d) => d.key)).size).toBe(2);
  expect((await server.draftGet(note.id)).body).toBe("第一份未提交草稿");
  expect((await second.draftGet(note.id)).body).toBe("第二份未提交草稿");
});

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

it("sends with the visible account even if another tab changes the global selection", async () => {
  const baseFetch = globalThis.fetch;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, options?: RequestInit) => {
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

it("recovers a newly loaded page even with a saved unchanged sync cursor", async () => {
  await server.synchronize();
  changed = false;
  vi.resetModules();
  server = await import("../src/data/server");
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
  expect(server.getSyncNotice()).toContain("浏览器缓存");
  vi.stubGlobal("fetch", original);
  const recovered = await server.synchronize();
  expect(recovered.data?.notes[0].id).toBe(note.id);
  expect(recovered.message).toBe("");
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
  server = await import("../src/data/server");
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
  server = await import("../src/data/server");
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
  server = await import("../src/data/server");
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
  await Promise.all(
    ["first", "second"].map((id) =>
      server.executeServer({ type: "note.create", note: { ...blank, id } }),
    ),
  );
  expect(created).toHaveLength(1);
  expect(created[0].folder_id).toBe("root-a");
  expect(created[0]).not.toHaveProperty("favorite");
  expect(server.resolveCreated("second")).toBe(note.id);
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

it("rebuilds after a rejected sync cursor without losing a draft", async () => {
  const original = (await server.loadServer()).notes[0];
  const { local, cacheHeaders } = await import("../src/data/note-cache");
  const { persist } = await import("../src/data/edit-session");
  const session = openEditor(original);
  await persist(session, { title: "本机", body: "B" });
  await cacheHeaders(await server.loadServer(), epoch, "invalid");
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
  server = await import("../src/data/server");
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
  server = await import("../src/data/server");
  expect((await server.loadServer()).notes[0].body).toBe("C");
  expect(await server.pending()).toBe(0);
  expect(await server.listDrafts()).toHaveLength(0);
  const { local } = await import("../src/data/note-cache");
  expect((await (await local).get("state", editor.key)).accepted).toBe(3);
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
  const { persist, discardDraft } = await import("../src/data/edit-session");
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
  const { persist, assertSettled, discardDraft } = await import(
    "../src/data/edit-session"
  );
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

it("checks an uncertain question by original receipt across renewal and reload, and requires confirmation for a new intent", async () => {
  const path = "/ai/questions",
    context = "original-chat",
    body = { question: "same", provider_id: "one" };
  const key =
    "gulunote.request." + JSON.stringify([epoch, path, context, body]);
  const posts: { operation: string; grant: string | null }[] = [],
    reads: string[] = [];
  let grant = "test-grant",
    committed = false;
  const confirm = vi.fn(() => false);
  vi.stubGlobal("window", { confirm });
  vi.stubGlobal("fetch", async (url: string, options: RequestInit = {}) => {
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
    posts.push({
      operation: JSON.parse(String(options.body)).operation_id,
      grant: new Headers(options.headers).get("X-Feature-Version"),
    });
    if (posts.length === 1) throw TypeError("lost");
    return Response.json({ data: { request_id: "new-job" } });
  });
  try {
    const send = (offer = false) =>
      server.writeRecoverable(path, body, context, offer);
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
    server = await import("../src/data/server");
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
    confirm.mockReturnValueOnce(true);
    expect(await send(true)).toEqual({ request_id: "new-job" });
    expect(posts).toHaveLength(2);
    expect(posts[1].operation).not.toBe(original);
    expect(posts[1].grant).toBe("renewed");
    expect(sessionStorage.getItem(key)).toBe(saved);
    committed = true;
    const result = await send();
    expect((await server.waitAI(result.request_id)).id).toBe("known");
    expect(sessionStorage.getItem(key)).toBeNull();
    expect(posts).toHaveLength(2);
    expect(confirm).toHaveBeenCalledTimes(2);
    expect(reads).toEqual(
      Array(4).fill(
        "/api/v1/operations/" + original + "?library_epoch=" + epoch,
      ),
    );
  } finally {
    vi.unstubAllGlobals();
  }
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
  const base = fetch;
  const posts: string[] = [];
  let renew = false;
  vi.stubGlobal("fetch", async (url: string, options: RequestInit = {}) => {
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
      const b = await import("../src/data/server");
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
      const after = await import("../src/data/server");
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
      await other.cacheHeaders(data, epoch);
      const reloaded = await import("../src/data/server");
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
      expect(server.confirmCodexLogin(method)).toBeNull();
      expect(requests).toHaveLength(0);
      confirm.mockReturnValue(true);
      const login = server.confirmCodexLogin(method)!;
      expect(await login(provider)).toEqual({ state: "pending" });
      await expect(login(provider)).rejects.toThrow("重新确认");
      const stale = server.confirmCodexLogin(method)!;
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

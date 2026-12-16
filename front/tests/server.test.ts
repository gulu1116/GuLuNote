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
      if (path === "/bootstrap")
        data = {
          library_epoch: epoch,
          csrf_token: "token",
          tree_revision: "1",
          sections: [
            { id: "section-a", code: "inbox", root_folder_id: "root-a" },
          ],
          capabilities: { management: true },
        };
      else if (
        path.endsWith("/children") ||
        path === "/tasks" ||
        path === "/tags"
      )
        data = { items: [] };
      else if (path === "/notes") data = { items: [note], next_cursor: null };
      else if (path === "/sync/note-bundles")
        data = { notes: [note], versions: [], assets: [] };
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
        data = { revision: note.revision };
      } else if (path.startsWith("/settings/") && options.method === "PUT")
        data = { revision: "1" };
      else throw Error("Unexpected request: " + path);
      return Response.json({ data });
    }),
  );
  server = await import("../src/data/server");
  await server.loadServer();
});

it("retains offline outbox and refreshes state after background synchronization", async () => {
  await server.draftPut(note.id, "草稿标题", "离线正文");
  offline = true;
  await expect(
    server.executeServer({
      type: "note.content",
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
  offline = true;
  await expect(
    server.executeServer({
      type: "note.content",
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

function mockTasks() {
  const original = globalThis.fetch;
  const scope = { library_epoch: epoch, library_id: "library" };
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
        run: (cmd: import("../src/data/repository").Command) => {
          action = server.executeServer(cmd);
          return action;
        },
      }),
    }));
    const Page =
      page === "Home"
        ? (await import("../src/pages/Home")).Home
        : (await import("../src/pages/Planner")).Planner;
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
        if (child.type === "button" && child.props.className === "check")
          buttons.push(child.props.onClick);
        find(child.props.children);
      });
    }
    function Capture() {
      find(Page());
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
  const { mergeTask } = await import("../src/data/tasks");
  const { scope } = mockTasks();
  const data = await server.loadServer();
  expect(() =>
    mergeTask(data, { ...scope, id: "T", revision: "6", note_ids: [] }),
  ).toThrow("更新版本");
});

it("keeps T1's receipt but reloads N after T2 and ignores an old continuation", async () => {
  const { mergeTask, submitTask, reverseTaskQuery } = await import(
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
  const afterT2 = mergeTask(data, second);
  const saved = await submitTask(command, api);
  expect(saved.note_task_counts.N).toBe(1);
  expect(api).toHaveBeenCalledTimes(3);
  expect(mergeTask(afterT2, saved).taskCounts).toBeUndefined();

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
  const { mergeTask, noteTaskRows, reverseTaskQuery, submitTask } =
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
  const cache = mergeTask(mergeTask(data, other), saved).tasks;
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

import "fake-indexeddb/auto";
import { beforeEach, expect, test, vi } from "vitest";
import {
  local,
  migrateCache,
  rememberBodies,
  SnapshotChanged,
  cachedBody,
  cacheMatches,
} from "../src/data/note-cache";
import { sanitizeCards } from "../src/lib/knowledge-cache";
import type { LibraryData, Note } from "../src/data/types";
import { defaultPreferences } from "../src/data/types";
import type { KnowledgeCard, KnowledgeSource } from "../src/lib/knowledge";
const note = {
  id: "n1",
  body: "完整正文 PRIVATE_TEXT",
  revision: 2,
  contentHash: "hash",
  libraryEpoch: "e1",
} as Note;
beforeEach(async () => {
  const db = await local;
  for (const name of ["state", "bodies", "outbox", "drafts"])
    await db.clear(name);
});
test.each(["late revision", "duplicate revision", "uncloneable row"])(
  "rolls back all buffered body writes, headers and cursor on %s",
  async (failure) => {
    const db = await local;
    const initial = {
      notes: [note],
      versions: [],
      assets: [],
      folders: [],
      tasks: [],
      preferences: defaultPreferences,
    };
    await rememberBodies(initial, "e1", { data: initial, cursor: "11" });
    const read = async () => ({
      bodies: await db.getAll("bodies"),
      state: await db.getAll("state"),
    });
    const before = await read();
    const notes = Array.from({ length: 70 }, (_, i) => ({ ...note, id: "new" + i }));
    const last = notes[67];
    if (failure === "uncloneable row") Object.assign(last, { malformed: () => {} });
    else {
      last.id = failure === "late revision" ? note.id : notes[66].id;
      last.revision = 1;
    }
    const next = { ...initial, notes };
    const writing = rememberBodies(next, "e1", {
      data: next,
      prior: "11",
      cursor: "12",
      prune: true,
    });
    if (failure === "uncloneable row")
      await expect(writing).rejects.toMatchObject({ name: "DataCloneError" });
    else await expect(writing).rejects.toBeInstanceOf(SnapshotChanged);
    expect(await read()).toEqual(before);
  },
);

test("keeps a peer's newer header even when it has no body index entry", async () => {
  const db = await local;
  const headers = [
    { ...note, body: "", bodyLoaded: false },
    { ...note, id: "other" },
    { ...note, body: "", bodyLoaded: false, revision: 5 },
  ];
  const data = {
    notes: headers, folders: [], tasks: [], versions: [], assets: [], preferences: defaultPreferences,
  };
  await db.put("state", { data, epoch: "e1", lazy: true, cursor: "11" }, "cache");
  await db.put("state", { epoch: "e1", cursor: "11" }, "sync_cursor");
  const before = await db.getAll("state");
  const notes = [{ ...note, id: "first" }, { ...note, revision: 3 }];
  await expect(rememberBodies({ notes, assets: [], versions: [] }, "e1", {
    data, prior: "11", cursor: "12", patch: true,
  })).rejects.toThrow("本机已有较新版本");
  expect(await db.getAll("state")).toEqual(before);
  expect(await db.count("bodies")).toBe(0);
});

test("rolls back a late body removal and keeps the last committed cursor", async () => {
  const db = await local;
  const notes = Array.from({ length: 75 }, (_, i) => ({ ...note, id: "entry-" + i }));
  const data = { notes, versions: [], assets: [], tasks: [], folders: [], preferences: defaultPreferences };
  await rememberBodies(data, "e1", { data, cursor: "11" });
  const before = await db.getAll("state");
  const original = IDBObjectStore.prototype.delete;
  const fault = vi.spyOn(IDBObjectStore.prototype, "delete").mockImplementation(function (
    this: IDBObjectStore, key,
  ) {
    if (this.name === "bodies" && key === "e1:entry-68") throw Error("late removal");
    return original.call(this, key);
  });
  try {
    await expect(rememberBodies({ notes: [], versions: [], assets: [] }, "e1", {
      data, prior: "11", cursor: "12", patch: true, removed: notes.map((n) => n.id),
    })).rejects.toThrow("late removal");
  } finally {
    fault.mockRestore();
  }
  expect(await db.getAll("state")).toEqual(before);
  expect(await db.count("bodies")).toBe(notes.length);
});

test("keeps the body index untouched for task and folder-only windows", async () => {
  const db = await local;
  const data = {
    notes: [note], versions: [], assets: [], tasks: [], folders: [],
    preferences: defaultPreferences,
  };
  await rememberBodies(data, "e1", { data, cursor: "10" });
  const key = "body_index:e1";
  const index = await db.get("state", key);
  const empty = { notes: [], versions: [], assets: [] };
  const get = vi.spyOn(IDBObjectStore.prototype, "get");
  const put = vi.spyOn(IDBObjectStore.prototype, "put");
  try {
    await rememberBodies(empty, "e1", { patch: true, data, mergeTasks: (value) => value });
    await rememberBodies(empty, "e1", { patch: true, data, tree: true, prior: "10", cursor: "11" });
    await expect(rememberBodies(empty, "e1", {
      patch: true, data, prior: "10", cursor: "12",
    })).rejects.toBeInstanceOf(SnapshotChanged);
    expect(get.mock.calls.filter(([k]) => k === key)).toEqual([]);
    expect(put.mock.calls.filter(([, k]) => k === key)).toEqual([]);
  } finally {
    get.mockRestore();
    put.mockRestore();
  }
  expect((await db.get("state", "cache")).cursor).toEqual("11");
  expect(await db.get("state", key)).toEqual(index);
  expect((await cachedBody("e1", note.id))?.note.body).toBe(note.body);
});

test("groups interleaved and shared attachments by owner in original order", async () => {
  const notes = [note, { ...note, id: "n2" }, { ...note, id: "n3" }];
  const assets = ["n2", "n1", "n1", "n2"].map((noteId, i) => ({
    id: i < 2 ? "shared" : "a" + i,
    noteId,
    type: "text/plain",
    name: "a" + i,
    createdAt: "2026-10-30T00:00:00Z",
    size: 30,
  }));
  const versions = assets.map(({ id, noteId, name, createdAt }) => ({
    id, noteId, title: name, body: name, createdAt,
  }));
  await rememberBodies({ notes, assets, versions }, "e1");
  for (const { id } of notes) {
    const bundle = await cachedBody("e1", id);
    expect(bundle?.assets).toEqual(assets.filter((a) => a.noteId === id));
    expect(bundle?.versions).toEqual(versions.filter((v) => v.noteId === id));
  }
});

test.each(["sync", "drop", "legacy", "new epoch"])(
  "migrates only the cache still present when the write transaction starts (%s)",
  async (change) => {
    const db = await local;
    const original = {
      notes: [note], versions: [], assets: [], tasks: [], folders: [],
      preferences: defaultPreferences,
    };
    const next = { ...original, notes: [{ ...note, id: "other", body: "另一页的内容" }] };
    await db.put("state", { epoch: "e1", data: original }, "cache");
    await db.put("drafts", { body: "不能覆盖" }, "e1:n1");
    const converting = migrateCache();
    // The original header read is queued first. Another window commits before conversion.
    await Promise.resolve();
    if (change === "sync") {
      await rememberBodies(next, "e1", { data: next, cursor: "42", prune: true });
    } else if (change === "new epoch") {
      const replacement = { epoch: "e2", data: next };
      await db.put("state", replacement, "cache");
      await expect(converting).rejects.toThrow("缓存知识库已切换");
      expect(await db.get("state", "cache")).toEqual(replacement);
      expect(await db.getAll("bodies")).toEqual([]);
      expect((await db.get("drafts", "e1:n1")).body).toBe("不能覆盖");
      return;
    } else if (change === "drop") {
      await db.delete("state", "cache");
    } else {
      await db.put("state", { epoch: "e1", data: next }, "cache");
    }
    const after = await converting;
    expect(await db.get("state", "cache")).toEqual(after);
    if (change === "drop") expect(after).toBeUndefined();
    else {
      expect(after.lazy).toBe(true);
      expect(after.data.notes.map((n: Note) => n.id)).toEqual(["other"]);
      expect((await cachedBody("e1", "other"))?.note.body).toBe("另一页的内容");
      if (change === "sync") expect(after.cursor).toBe("42");
    }
    expect(await cachedBody("e1", note.id)).toBeUndefined();
    expect((await db.get("drafts", "e1:n1")).body).toBe("不能覆盖");
  },
);

test("old full cache becomes headers plus individual bodies without losing drafts or pending writes", async () => {
  const db = await local;
  const data = {
    notes: [note],
    versions: [
      {
        id: "v",
        noteId: "n1",
        body: "原版本",
        title: "旧标题",
        createdAt: "2026-10-30T00:00:00Z",
      },
    ],
    assets: [],
    tasks: [],
    folders: [],
    preferences: defaultPreferences,
  } as LibraryData;
  await db.put("state", { epoch: "e1", data }, "cache");
  await db.put("drafts", { body: "未同步的草稿" }, "e1:n1");
  await db.put("outbox", { operation_id: "pending", markdown: "离线修改" });
  const cache = await migrateCache();
  expect(cache.data.notes[0].body).toBe("");
  expect(cache.data.notes[0].bodyLoaded).toBe(false);
  expect(cache.data.versions).toEqual([]);
  expect((await cachedBody("e1", "n1"))?.note.body).toBe(note.body);
  expect((await cachedBody("e1", "n1"))?.versions[0].body).toBe("原版本");
  expect(await cachedBody("e2", "n1")).toBeUndefined();
  expect((await db.get("drafts", "e1:n1")).body).toBe("未同步的草稿");
  expect((await db.get("outbox", "pending")).markdown).toBe("离线修改");
  expect(
    cacheMatches({ ...note, revision: 3 }, { revision: "2", hash: "hash" }),
  ).toBe(false);
  expect(cacheMatches(note, { revision: "2", hash: "hash" })).toBe(true);
  expect(
    cacheMatches(
      { ...note, revision: 3, contentHash: "changed" },
      { revision: "2", hash: "hash" },
    ),
  ).toBe(false);
});
test("unavailable notes, tasks and PDFs redact generated answers and older project versions while keeping personal notes", () => {
  const source = {
    id: "n1",
    note_id: "n1",
    kind: "note",
    status: "current",
    excerpt: "PRIVATE_TEXT",
    current_excerpt: "PRIVATE_TEXT",
    title: "来源",
  } as KnowledgeSource;
  const base = {
    id: "c",
    kind: "study",
    title: "PRIVATE_TEXT?",
    body: "PRIVATE_TEXT",
    sources: [source],
    payload: {
      question: "PRIVATE_TEXT?",
      answer: "PRIVATE_TEXT",
      user_notes: "独立备注",
    },
    history: [],
  } as unknown as KnowledgeCard;
  const visible = { notes: [] as Note[], tasks: [], assets: [] };
  const clean = sanitizeCards([base], visible)[0];
  expect(JSON.stringify(clean)).not.toContain("PRIVATE_TEXT");
  expect(clean.payload.user_notes).toBe("独立备注");
  expect(clean.state).toBe("missing");
  const version = {
    ...base,
    kind: "project",
    title: "项目",
    body: "当前有效总结",
    payload: { user_notes: "独立备注" },
    sources: [],
    history: [
      {
        revision: "1",
        updated_at: "2026-10-30",
        body: "PRIVATE_TEXT",
        sources: [source],
      },
    ],
  } as KnowledgeCard;
  expect(JSON.stringify(sanitizeCards([version], visible))).not.toContain(
    "PRIVATE_TEXT",
  );
  for (const kind of ["task", "pdf"] as const) {
    const card = {
      ...base,
      sources: [{ ...source, kind, id: "missing", note_id: "" }],
    };
    expect(sanitizeCards([card], visible)[0].body).toBe("");
  }
});

test("redacts every matching card cache with one visibility snapshot per reload", async () => {
  const { sanitizeKnowledgeCache } = await import("../src/lib/knowledge-cache");
  const { vi } = await import("vitest");
  const card = (id: string) => ({
    kind: "study", sources: [{ kind: "note", id, note_id: id, status: "current" }],
    body: "saved", payload: { user_notes: "我的备注" },
  });
  const raw = JSON.stringify([card("n1"), card("n2")]);
  const prefix = "gulunote.cards.epoch.";
  const cache = new Map([
    [prefix + "study.false", raw],
    [prefix + "study.true", "damaged"],
    [prefix + "review.false", raw],
    ["gulunote.cards.another.study.false", raw],
  ]);
  vi.stubGlobal("localStorage", {
    length: cache.size,
    key: (i: number) => [...cache.keys()][i],
    getItem: (key: string) => cache.get(key),
    setItem: (key: string, value: string) => cache.set(key, value),
  });
  try {
    let reads = 0;
    const n = { ...note, get id() { reads++; return "n1"; } };
    const visible = { notes: [n], assets: [], tasks: [] };
    sanitizeKnowledgeCache(visible, "epoch");
    expect(reads).toBe(1);
    for (const suffix of ["study.false", "review.false"]) {
      const [a, b] = JSON.parse(cache.get(prefix + suffix)!);
      expect(a).toEqual(card("n1"));
      expect(b).toMatchObject({ body: "", payload: { user_notes: "我的备注" } });
    }
    expect(cache.get(prefix + "study.true")).toBe("damaged");
    expect(cache.get("gulunote.cards.another.study.false")).toBe(raw);
    sanitizeKnowledgeCache({ ...visible, notes: [] }, "epoch");
    expect(cache.get(prefix + "study.false")).not.toContain("saved");
    expect(cache.get(prefix + "review.false")).not.toContain("saved");
  } finally {
    vi.unstubAllGlobals();
  }
});

test("a partial task page masks unknown sources without destroying their saved card", async () => {
  const { sanitizeKnowledgeCache } = await import("../src/lib/knowledge-cache");
  const { vi } = await import("vitest");
  const card = {
    kind: "study",
    sources: [{ kind: "task", id: "other" }],
    body: "saved",
    payload: {},
  } as unknown as KnowledgeCard;
  const partial = { notes: [], assets: [], tasks: [], taskCursor: "next" };
  let json = JSON.stringify([card]);
  vi.stubGlobal("localStorage", {
    length: 1,
    key: () => "gulunote.cards.epoch.list",
    getItem: () => json,
    setItem: (_: string, v: string) => {
      json = v;
    },
  });
  try {
    sanitizeKnowledgeCache(partial, "epoch");
    expect(JSON.parse(json)[0].body).toBe("saved");
    expect(sanitizeCards([card], partial)[0].body).toBe("");
    sanitizeKnowledgeCache({ ...partial, taskCursor: null }, "epoch");
    expect(JSON.parse(json)[0].body).toBe("");
  } finally {
    vi.unstubAllGlobals();
  }
});

test("a response started before another page masked a source cannot restore it", async () => {
  const { beginCardRead, saveCards } = await import(
    "../src/lib/knowledge-cache"
  );
  const { vi } = await import("vitest");
  const storage = new Map<string, string>();
  vi.stubGlobal("localStorage", {
    key: (i: number) => [...storage.keys()][i],
    get length() {
      return storage.size;
    },
    getItem: (key: string) => storage.get(key) ?? null,
    setItem: (key: string, value: string) => storage.set(key, value),
  });
  try {
    const key = "gulunote.cards.epoch.study.true";
    const review = "gulunote.cards.epoch.review.true";
    const task = {
      kind: "task",
      id: "task",
      note_id: null,
      source_revision: 1,
      content_hash: "hash",
      status: "current",
      excerpt: "private",
      current_excerpt: "private",
    };
    const note = {
      kind: "note",
      id: "note",
      status: "current",
      excerpt: "readable",
    };
    const card = {
      id: "card",
      kind: "study",
      request_id: "req",
      body: "private",
      payload: { answer: "private" },
      sources: [task, note],
    } as unknown as KnowledgeCard;
    const other = { ...card, id: "other", request_id: "otherRequest" };
    const rows = [card, other];
    saveCards(key, rows);
    const delayed = beginCardRead("epoch");
    const hide = () =>
      saveCards(
        review,
        beginCardRead("epoch")([
          {
            ...card,
            state: "missing",
            body: "",
            payload: {},
            sources: [
              {
                ...card.sources[0],
                status: "missing",
                excerpt: "",
                current_excerpt: "",
              },
              card.sources[1],
            ],
          },
        ]),
      );
    hide();
    const masked = JSON.parse(storage.get(key)!);
    expect(masked[0].sources[0].status).toBe("missing");
    expect(JSON.stringify(masked[0])).not.toContain("private");
    saveCards(key, delayed(rows));
    expect(JSON.parse(storage.get(key)!)).toEqual(masked);
    expect(masked[0].sources[1]).toEqual(note);
    expect(masked[1]).toEqual(other);
    const afterFirst = beginCardRead("epoch");
    hide();
    expect(afterFirst(rows)[0].body).toBe("");
    expect(beginCardRead("epoch")(rows)).toEqual(rows);
  } finally {
    vi.unstubAllGlobals();
  }
});

test("missing identity fields on both sides never substitute for a task's explicit null note_id", async () => {
  const { beginCardRead, saveCards } = await import(
    "../src/lib/knowledge-cache"
  );
  const { vi } = await import("vitest");
  const key = "gulunote.cards.proof.project.true";
  let raw = "";
  vi.stubGlobal("localStorage", {
    key: () => key,
    length: 1,
    getItem: () => raw,
    setItem: (_: string, value: string) => {
      raw = value;
    },
  });
  try {
    for (const omit of [
      "kind",
      "id",
      "request_id",
      "source.kind",
      "source.id",
      "source.note_id",
      "source.source_revision",
      "source.content_hash",
      "version.revision",
      "version.updated_at",
      "none",
    ]) {
      const task = {
        kind: "task",
        id: "t",
        note_id: null,
        source_revision: 1,
        content_hash: "hash",
        status: "current",
        excerpt: "private",
        current_excerpt: "private",
      };
      const version = {
        revision: "1",
        updated_at: "2026-01-01",
        body: "old",
        sources: [task],
      };
      const card = {
        id: "c",
        kind: "project",
        request_id: "req",
        body: "new",
        sources: [task],
        payload: {},
        history: [version],
      };
      const [group, field] = omit.split(".");
      const row =
        group === "source" ? task : group === "version" ? version : card;
      Reflect.deleteProperty(row, field || group);
      saveCards(key, [card as unknown as KnowledgeCard]);
      task.status = "missing";
      beginCardRead("proof")([card as unknown as KnowledgeCard]);
      const [saved] = JSON.parse(raw);
      expect(saved.body, omit).toBe(
        group === "version" || omit === "none" ? "" : "new",
      );
      expect(saved.history[0].body, omit).toBe(
        omit === "request_id" || omit === "none" ? "" : "old",
      );
    }
  } finally {
    vi.unstubAllGlobals();
  }
});

import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { IDBFactory } from "fake-indexeddb";
import "fake-indexeddb/auto";

beforeEach(() => {
  vi.stubGlobal("indexedDB", new IDBFactory());
});
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function pause() {
  let release!: () => void, signal!: () => void;
  const waiting = new Promise<void>((r) => {
    release = r;
  });
  const started = new Promise<void>((r) => {
    signal = r;
  });
  return {
    started,
    release,
    hold: () => {
      signal();
      return waiting;
    },
  };
}

type Group = { kind: "note" | "folder"; id: string };
const groups: Group[] = [
  { kind: "note", id: "note" },
  { kind: "folder", id: "root" },
];
const scope = { library_id: "lib", library_epoch: "epoch" };

// 两页各有独立连接和确认回调，只共享本机 IndexedDB。
async function page(group: Group, link: boolean, current = () => true) {
  vi.resetModules();
  const server = await import("../src/data/session");
  const trash = await import("../src/pages/Trash");
  await server.connect();
  const args = [
    link ? "note" : null,
    server.recoveryScope(),
    group,
    current,
  ] as const;
  const open = () => trash.restoreFromLink(...args, null);
  const confirm = (
    item: NonNullable<Awaited<ReturnType<typeof open>>>,
    dest: string,
  ) =>
    trash.restoreFromLink(...args, item, async (send) => {
      await send("/trash/" + group.kind + "/" + group.id + "/restore", {
        ...scope,
        expected_revision: item.revision,
        target_folder_id: dest,
        new_name: group.kind === "folder" ? dest : undefined,
      });
    });
  return {
    open,
    confirm,
    connect: server.connect,
    check: trash.checkStoredRestore,
    cancel: trash.cancelRestoreReservation,
    db: await (await import("../src/data/note-cache")).local,
    records: () => trash.unlistedRestores([]),
  };
}

function service(group: Group) {
  const posts: {
    operation_id: string;
    expected_revision: string;
    target_folder_id: string;
    authorization_version: string;
    new_name?: string;
  }[] = [];
  const gets: string[] = [];
  const s = {
    revision: "4",
    grant: "1",
    epoch: "epoch",
    member: true,
    drop: false,
    receipt: "unknown",
    pauseList: undefined as ReturnType<typeof pause> | undefined,
    pauseReceipt: undefined as ReturnType<typeof pause> | undefined,
    failList: false,
  };
  vi.stubGlobal("fetch", async (url: string, o: RequestInit = {}) => {
    const ok = (data: unknown) => Response.json({ data });
    if (url.endsWith("/bootstrap"))
      return ok({
        ...scope,
        library_epoch: s.epoch,
        authorization_version: s.grant,
        capabilities: { management: true, note_recovery_v1: true },
      });
    if (url.includes("/trash?")) return ok({ group: s.member ? group : null });
    if (url.endsWith("/trash")) {
      const response = ok({
        items: s.revision ? [{ ...scope, ...group, revision: s.revision }] : [],
      });
      const gate = s.pauseList;
      s.pauseList = undefined;
      await gate?.hold();
      if (s.failList) throw new TypeError("offline");
      return response;
    }
    if (url.includes("/operations/")) {
      gets.push(url);
      const response =
        s.receipt === "410"
          ? Response.json({ error: { code: "GONE" } }, { status: 410 })
          : ok({ state: s.receipt, result: { restored: true, id: group.id } });
      const gate = s.pauseReceipt;
      s.pauseReceipt = undefined;
      await gate?.hold();
      return response;
    }
    if (url.endsWith("/restore")) {
      posts.push(JSON.parse(String(o.body)));
      if (s.drop) throw new TypeError("lost");
      return ok({ restored: true, id: group.id });
    }
    throw Error(url);
  });
  return { s, posts, gets };
}

const cases = groups.flatMap((group) =>
  [true, false].flatMap((link) =>
    ["ordinary", "mixed", "renewed"].flatMap((pair) =>
      [false, true].map((drop) => ({ group, link, pair, drop })),
    ),
  ),
);
it.each(cases)(
  "reserves $group.kind r4 before the last list read ($pair, holder link=$link, lost=$drop)",
  async ({ group, link, pair, drop }) => {
    const { s, posts, gets } = service(group);
    const a = await page(group, !link),
      b = await page(group, link);
    expect(a.connect).not.toBe(b.connect);
    let receipt: ReturnType<typeof pause> | undefined,
      late: Promise<void> | undefined;
    if (pair !== "ordinary") {
      s.revision = "2";
      s.drop = true;
      await expect(a.confirm((await a.open())!, "prior")).rejects.toThrow();
      s.revision = "";
      if (pair === "mixed") {
        const [old] = await b.records();
        s.receipt = "committed";
        receipt = s.pauseReceipt = pause();
        late = b.check(old, () => true);
        await receipt.started;
      }
      s.revision = "4";
      s.receipt = group.kind === "folder" ? "410" : "unknown";
    }
    const left = (await a.open())!;
    expect(!!left.newRound).toBe(pair !== "ordinary");
    receipt?.release();
    await late;
    const right = (await b.open())!;
    expect(!!right.newRound).toBe(pair === "renewed");
    const before = await b.records();
    const start = posts.length,
      query = gets.length;
    s.receipt = "unknown";
    s.drop = drop;
    const list = (s.pauseList = pause());
    const holding = b.confirm(right, "work");
    await list.started;
    const occupied = await a.records();
    const [contender] = await Promise.allSettled([a.confirm(left, "study")]);
    const sentWhileHeld = posts.length - start;
    list.release();
    const [result] = await Promise.allSettled([holding]);
    expect(posts.slice(start)).toHaveLength(1);
    expect(sentWhileHeld).toBe(0);
    const owner = occupied.find((r) => r.pending.revision === "4")!;
    expect(posts[start]).toMatchObject({
      operation_id: owner.pending.operation,
      expected_revision: "4",
      authorization_version: "1",
      target_folder_id: "work",
    });
    if (group.kind === "folder") expect(posts[start].new_name).toBe("work");
    expect(contender.status).toBe("rejected");
    expect(result.status).toBe(drop ? "rejected" : "fulfilled");
    if (drop) await expect(a.open()).rejects.toThrow();
    expect(gets.slice(query)).toEqual(
      Array(drop ? 3 : 1).fill(
        "/api/v1/operations/" +
          owner.pending.operation +
          "?library_epoch=epoch",
      ),
    );
    expect(owner.pending.phase).toBe("reserved");
    const sent = occupied.map((r) =>
      r === owner ? { ...r, pending: { ...r.pending, phase: "sending" } } : r,
    );
    expect(await b.records()).toEqual(drop ? sent : before);
  },
);

it.each(
  groups.flatMap((group) =>
    [false, true].flatMap((renewed) =>
      ["offline", "epoch", "permission", "member", "revision"].map(
        (reason) => ({ group, renewed, reason }),
      ),
    ),
  ),
)(
  "releases only the unsent $group.kind reservation on $reason (renewed=$renewed)",
  async ({ group, reason, renewed }) => {
    const { s, posts } = service(group);
    const a = await page(group, true);
    // 观察页保持原库代，独立于提交页的重连和权限变化。
    const observer = await page(group, false);
    if (renewed) {
      s.revision = "2";
      s.drop = true;
      await expect(a.confirm((await a.open())!, "prior")).rejects.toThrow();
      s.revision = "4";
      s.drop = false;
    }
    const before = await observer.records();
    const item = (await a.open())!;
    if (reason === "member") {
      s.member = false;
      await expect(a.confirm(item, "work")).rejects.toThrow();
    } else {
      if (reason === "revision") s.revision = "6";
      const list = (s.pauseList = pause());
      const attempt = a.confirm(item, "work");
      await list.started;
      const held = await observer.records();
      if (reason === "epoch") s.epoch = "changed";
      if (reason === "permission") s.grant = "2";
      if (reason === "offline") s.failList = true;
      await a.connect();
      list.release();
      await expect(attempt).rejects.toThrow();
      expect(held).toHaveLength(before.length + 1);
    }
    expect(await observer.records()).toEqual(before);
    expect(posts).toHaveLength(renewed ? 1 : 0);
  },
);

it.each(
  groups.flatMap((group) => [true, false].map((link) => ({ group, link }))),
)(
  "revokes the paused $group.kind holder (link=$link) before a new choice, even on the same key",
  async ({ group, link }) => {
    const { s, posts } = service(group);
    const b = await page(group, link),
      a = await page(group, !link);
    const first = (await b.open())!;
    const list = (s.pauseList = pause());
    const stale = b.confirm(first, "work");
    await list.started;
    const [held] = await a.records();
    await expect(a.open()).rejects.toMatchObject({ reservation: held });
    await a.cancel(held, () => true);
    expect(await b.records()).toEqual([]);
    const fresh = await page(group, link);
    const item = (await fresh.open())!;
    expect(posts).toHaveLength(0);
    const next = (s.pauseList = pause());
    const submit = fresh.confirm(item, "study");
    await next.started;
    const [replacement] = await a.records();
    expect(replacement.key).toEqual(held.key);
    expect(replacement.pending.operation).not.toBe(held.pending.operation);
    list.release();
    await expect(stale).rejects.toThrow();
    await expect(a.cancel(held, () => true)).rejects.toThrow();
    expect(await a.records()).toEqual([replacement]);
    expect(posts).toHaveLength(0);
    next.release();
    await submit;
    expect(posts).toEqual([
      expect.objectContaining({
        operation_id: replacement.pending.operation,
        target_folder_id: "study",
        expected_revision: "4",
        authorization_version: "1",
      }),
    ]);
  },
);

it.each(groups)(
  "keeps the granted $kind operation on lost responses, reload and stale cancel",
  async (group) => {
    const { s, posts, gets } = service(group);
    const b = await page(group, false),
      a = await page(group, true);
    const item = (await b.open())!;
    const list = (s.pauseList = pause());
    s.drop = true;
    const attempt = b.confirm(item, "work");
    await list.started;
    const [held] = await a.records();
    list.release();
    await expect(attempt).rejects.toThrow();
    const [sent] = await a.records();
    expect(sent.pending.phase).toBe("sending");
    await expect(a.cancel(held, () => true)).rejects.toThrow();
    const fresh = await page(group, false);
    for (s.receipt of ["unknown", "410"]) {
      await expect(fresh.open()).rejects.toMatchObject({
        reservation: undefined,
      });
      expect(await fresh.records()).toEqual([sent]);
    }
    expect(gets).toEqual(
      Array(3).fill(
        "/api/v1/operations/" + sent.pending.operation + "?library_epoch=epoch",
      ),
    );
    expect(posts).toHaveLength(1);
  },
);

it.each(["read", "write", "commit"])(
  "fails closed on %s failure in the send transaction",
  async (fault) => {
    const { s, posts } = service(groups[0]);
    const b = await page(groups[0], true);
    const item = (await b.open())!;
    const list = (s.pauseList = pause());
    const attempt = b.confirm(item, "work");
    await list.started;
    const create = IDBObjectStore.prototype.put;
    if (fault === "read")
      vi.spyOn(IDBObjectStore.prototype, "get").mockImplementationOnce(() => {
        throw Error("read");
      });
    else
      vi.spyOn(IDBObjectStore.prototype, "put").mockImplementationOnce(
        function (this: IDBObjectStore, value, key) {
          if (fault === "write") throw Error("write");
          const req = create.call(this, value, key);
          req.addEventListener("success", () => this.transaction.abort());
          return req;
        },
      );
    list.release();
    await expect(attempt).rejects.toThrow();
    expect(posts).toHaveLength(0);
  },
);

it.each([
  "operation",
  "groupId",
  "kind",
  "libraryId",
  "libraryEpoch",
  "revision",
  "owner",
  "confirmationScope",
  "phase",
])("cannot send or clear a reservation after its %s changed", async (field) => {
  const { s, posts } = service(groups[1]);
  const b = await page(groups[1], true);
  const item = (await b.open())!;
  const list = (s.pauseList = pause());
  const attempt = b.confirm(item, "work");
  await list.started;
  const [held] = await b.records();
  const replacement = {
    ...held.pending,
    [field]: field === "phase" ? undefined : "changed",
  };
  await b.db.put("state", replacement, held.key);
  list.release();
  await expect(attempt).rejects.toThrow();
  await expect(b.cancel(held, () => true)).rejects.toThrow();
  expect(await b.db.get("state", held.key)).toEqual(replacement);
  expect(posts).toHaveLength(0);
});

it("keeps the operation read-only when the page leaves just after the send grant commits", async () => {
  const { s, posts } = service(groups[0]);
  let live = true;
  const b = await page(groups[0], true, () => live);
  const first = (await b.open())!;
  const list = (s.pauseList = pause());
  const attempt = b.confirm(first, "work");
  await list.started;
  const [held] = await b.records();
  const put = IDBObjectStore.prototype.put;
  vi.spyOn(IDBObjectStore.prototype, "put").mockImplementationOnce(function (
    this: IDBObjectStore,
    value,
    key,
  ) {
    this.transaction.addEventListener("complete", () => {
      live = false;
    });
    return put.call(this, value, key);
  });
  list.release();
  await expect(attempt).rejects.toThrow();
  expect(live).toBe(false);
  const fresh = await page(groups[0], false);
  await expect(fresh.cancel(held, () => true)).rejects.toThrow();
  await expect(fresh.open()).rejects.toMatchObject({ reservation: undefined });
  const [sent] = await fresh.records();
  expect(sent.pending).toEqual({ ...held.pending, phase: "sending" });
  expect(posts).toEqual([]);
});

it.each(["read", "delete", "commit", "authorization", "epoch"])(
  "does not offer a replacement when cancellation fails on %s",
  async (fault) => {
    const { s, posts } = service(groups[1]);
    const b = await page(groups[1], false),
      a = await page(groups[1], true);
    const item = (await b.open())!;
    const list = (s.pauseList = pause());
    const attempt = b.confirm(item, "work");
    await list.started;
    const [held] = await a.records();
    if (fault === "authorization") s.grant = "2";
    else if (fault === "epoch") s.epoch = "other";
    else if (fault === "read")
      vi.spyOn(IDBObjectStore.prototype, "get").mockImplementationOnce(() => {
        throw Error("read");
      });
    else {
      const remove = IDBObjectStore.prototype.delete;
      vi.spyOn(IDBObjectStore.prototype, "delete").mockImplementationOnce(
        function (this: IDBObjectStore, key) {
          if (fault === "delete") throw Error("delete");
          const req = remove.call(this, key);
          req.addEventListener("success", () => this.transaction.abort());
          return req;
        },
      );
    }
    await expect(a.cancel(held, () => true)).rejects.toThrow();
    expect(await b.records()).toEqual([held]);
    expect(posts).toEqual([]);
    // 取消并未提交，持有者仍须复读。本例令其明确读失败，不发送。
    s.failList = true;
    list.release();
    await expect(attempt).rejects.toThrow();
    expect(posts).toEqual([]);
  },
);

it.each(groups)(
  "never cancels a legacy $kind operation without a phase",
  async (group) => {
    const { s, posts } = service(group);
    const a = await page(group, true);
    const key = ["restore-from-link", "lib.epoch", "note"];
    const old = {
      operation: "existing",
      groupId: group.id,
      kind: group.kind,
      revision: "4",
      libraryId: "lib",
      libraryEpoch: "epoch",
    };
    await a.db.put("state", old, key);
    const [entry] = await a.records();
    for (s.receipt of ["410", "unknown"]) {
      await expect(a.open()).rejects.toMatchObject({ reservation: undefined });
      await expect(a.cancel(entry, () => true)).rejects.toThrow();
      expect(await a.db.get("state", key)).toEqual(old);
    }
    expect(posts).toEqual([]);
  },
);

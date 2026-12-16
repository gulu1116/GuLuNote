import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { IDBFactory } from "fake-indexeddb";
import "fake-indexeddb/auto";

beforeEach(() => {
  vi.stubGlobal("indexedDB", new IDBFactory());
});
afterEach(() => {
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
async function page(group: Group, link: boolean) {
  vi.resetModules();
  const server = await import("../src/data/server");
  const trash = await import("../src/pages/Trash");
  await server.connect();
  const args = [
    link ? "note" : null,
    server.recoveryScope(),
    group,
    () => true,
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
    expect(await b.records()).toEqual(drop ? occupied : before);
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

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

test("the editor leave callback rechecks C after saving A and waiting for B", async () => {
  const { inputGuard, registerLeaveGuard, prepareLeave } = await import(
    "../src/data/pending-editor"
  );
  let release!: () => void, save!: () => void;
  const a = new Promise<void>((r) => (save = r));
  const b = new Promise<boolean>((r) => (release = () => r(true)));
  let current = {
    session: {},
    dirty: true,
    seq: 1,
    composing: false,
    conflict: false,
    durable: Promise.resolve(true),
  };
  const cleanup = registerLeaveGuard(
    "abc",
    inputGuard(
      () => current,
      () => a,
    ),
  );
  try {
    const result = prepareLeave("navigate");
    current = { ...current, seq: 2, durable: b };
    save();
    await Promise.resolve();
    current = { ...current, seq: 3, durable: Promise.resolve(false) };
    release();
    expect(await result).toEqual([{ noteId: "abc", status: "needs-action" }]);
    current = { ...current, durable: Promise.resolve(true) };
    expect(await prepareLeave("navigate")).toEqual([
      { noteId: "abc", status: "local" },
    ]);
    current = { ...current, dirty: false };
    expect(await prepareLeave("navigate")).toEqual([
      { noteId: "abc", status: "confirmed" },
    ]);
  } finally {
    cleanup();
  }
});
test("coalesces live instances by strictest status and stops if ownership changes while awaiting", async () => {
  const { registerLeaveGuard, prepareLeave } = await import(
    "../src/data/pending-editor"
  );
  const first = registerLeaveGuard("same", async () => "local");
  const second = registerLeaveGuard("same", async () => "confirmed");
  const third = registerLeaveGuard("same", async () => "needs-action");
  expect(await prepareLeave("navigate")).toEqual([
    { noteId: "same", status: "needs-action" },
  ]);
  third();
  expect(await prepareLeave("navigate")).toEqual([
    { noteId: "same", status: "local" },
  ]);
  const race = prepareLeave("navigate");
  first();
  expect(await race).toEqual([{ noteId: "same", status: "needs-action" }]);
  expect(await prepareLeave("navigate")).toEqual([
    { noteId: "same", status: "confirmed" },
  ]);
  second();
});

test("the editor navigation callback rechecks IME, target, unmount and final input against a blocked memory route", async () => {
  const { createMemoryRouter } = await import("react-router-dom");
  const { inputGuard, registerLeaveGuard, checkNavigation } = await import(
    "../src/data/pending-editor"
  );
  const router = createMemoryRouter(
    [{ path: "/notes/:id" }, { path: "/home" }],
    { initialEntries: ["/notes/A"] },
  );
  let state = {
    session: {},
    dirty: true,
    seq: 1,
    composing: true,
    conflict: false,
    durable: Promise.resolve(true),
  };
  let instance = {},
    target = "home",
    saves = 0;
  const register = () =>
    registerLeaveGuard(
      "A",
      inputGuard(
        () => state,
        async () => {
          saves++;
        },
      ),
    );
  let cleanup = register();
  const read = () => ({
    target,
    instance,
    noteId: "A",
    seq: state.seq,
    composing: state.composing,
  });
  const block = async () => {
    router.getBlocker("editor", () => true);
    await router.navigate("/home");
    const blocker = router.state.blockers.get("editor")!;
    if (blocker.state !== "blocked") throw Error("expected blocked");
    return blocker;
  };
  const fail = (e: unknown) => {
    throw e;
  };
  try {
    await checkNavigation(read, await block(), async () => {}, fail);
    expect(saves).toBe(0);
    expect(router.state.location.pathname).toBe("/notes/A");
    state.composing = false;
    await checkNavigation(
      read,
      await block(),
      async () => {
        state.seq++;
      },
      fail,
    );
    expect(router.state.location.pathname).toBe("/notes/A");
    for (const replacement of ["target", "instance"]) {
      const old = await block();
      let finish!: (confirmation: boolean) => void;
      state.durable = new Promise((r) => (finish = r));
      const waiting = checkNavigation(read, old, async () => {}, fail);
      await Promise.resolve();
      if (replacement === "target") target = "next";
      else {
        cleanup();
        instance = {};
        cleanup = register();
      }
      finish(true);
      await waiting;
      expect(router.state.location.pathname).toBe("/notes/A");
      old.reset();
    }
    state.durable = Promise.resolve(false);
    await checkNavigation(read, await block(), async () => {}, fail);
    expect(router.state.location.pathname).toBe("/notes/A");
    state.durable = Promise.resolve(true);
    await checkNavigation(read, await block(), async () => {}, fail);
    expect(router.state.location.pathname).toBe("/home");
  } finally {
    cleanup();
    router.dispose();
  }
});

test("checks secondary instance changes and revoked local proof immediately before proceeding", async () => {
  const { inputGuard, registerLeaveGuard, checkNavigation } = await import(
    "../src/data/pending-editor"
  );
  const instance = {},
    read = () => ({
      instance,
      seq: 1,
      target: "home",
      noteId: "A",
      composing: false,
    });
  let valid = true;
  const state = {
    session: {},
    dirty: true,
    seq: 1,
    composing: false,
    conflict: false,
    durable: Promise.resolve(true),
    verifyLocal: async () => valid,
  };
  const first = registerLeaveGuard("A", async () => "confirmed");
  const second = registerLeaveGuard(
    "A",
    inputGuard(
      () => state,
      async () => {},
    ),
  );
  let advanced = 0,
    stopped = 0;
  const nav = (fn: () => void) =>
    checkNavigation(
      read,
      { proceed: () => advanced++, reset: () => stopped++ },
      async () => {
        fn();
      },
      (e) => {
        throw e;
      },
    );
  try {
    await nav(() => state.seq++);
    await nav(() => (valid = false));
    valid = true;
    state.durable = Promise.resolve(false);
    await nav(() => {});
    expect([advanced, stopped]).toEqual([0, 3]);
    state.durable = Promise.resolve(true);
    await nav(() => {});
    expect([advanced, stopped]).toEqual([1, 3]);
  } finally {
    first();
    second();
  }
});

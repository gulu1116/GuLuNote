import { expect, it, vi } from "vitest";
import { observeResult } from "../src/lib/observe";

it.each(["resolve", "reject"] as const)(
  "ignores a previous request which completes with %s after remount",
  async (settle) => {
    const first =
      settle === "reject" ? Promise.reject(Error("stale")) : Promise.resolve("old");
    const next = Promise.resolve("new");
    const apply = vi.fn();
    const fail = vi.fn();
    const dispose = observeResult(first, apply, fail);
    dispose();
    const close = observeResult(next, apply, fail);
    await Promise.allSettled([first, next]);
    expect(apply.mock.calls).toEqual([["new"]]);
    expect(fail).not.toHaveBeenCalled();
    close();
  },
);

it("routes load errors and response validation failures to the active view", async () => {
  const fail = vi.fn();
  const offline = Error("offline");
  const stale = Error("different library");
  observeResult(Promise.reject(offline), vi.fn(), fail);
  observeResult(
    Promise.resolve("other"),
    () => {
      throw stale;
    },
    fail,
  );
  await Promise.resolve();
  await Promise.resolve();
  expect(fail.mock.calls).toEqual([[offline], [stale]]);
});

it("checks again if cleanup runs between validation and the error callback", async () => {
  const fail = vi.fn();
  const close = observeResult(
    Promise.resolve(1),
    () => {
      throw Error("stale");
    },
    fail,
  );
  await Promise.resolve();
  close();
  await Promise.resolve();
  expect(fail).not.toHaveBeenCalled();
});

it("aborts the request and ignores an outstanding result even if it settles", async () => {
  const controller = new AbortController();
  const apply = vi.fn();
  const fail = vi.fn();
  const dispose = observeResult(Promise.resolve(1), apply, fail, controller);
  expect(controller.signal.aborted).toBe(false);
  dispose();
  expect(controller.signal.aborted).toBe(true);
  await Promise.resolve();
  expect(apply).not.toHaveBeenCalled();
  expect(fail).not.toHaveBeenCalled();
});

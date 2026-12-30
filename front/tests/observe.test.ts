import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { aiRunning } from "../src/lib/providers";
import { observeAfter, observeResult, pollStatus, watchRefresh } from "../src/lib/observe";

it.each(["resolve", "reject"] as const)(
  "ignores a previous request which completes with %s after remount",
  async (settle) => {
    const first =
      settle === "reject"
        ? Promise.reject(Error("stale"))
        : Promise.resolve("old");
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
  const dispose = observeResult(Promise.resolve(1), apply, fail, { controller });
  expect(controller.signal.aborted).toBe(false);
  dispose();
  expect(controller.signal.aborted).toBe(true);
  await Promise.resolve();
  expect(apply).not.toHaveBeenCalled();
  expect(fail).not.toHaveBeenCalled();
});

it.each(["ok", "failed", "closed"] as const)(
  "waits for async validation before settling the active view (%s)",
  async (outcome) => {
    let finish!: () => void;
    const gate = new Promise<void>((resolve) => {
      finish = resolve;
    });
    const events: string[] = [];
    const close = observeResult(
      Promise.resolve("ready"),
      async (value) => {
        events.push(value);
        await gate;
        if (outcome !== "ok") throw Error("invalid");
      },
      (error) => events.push(error.message),
      { settled: () => events.push("done") },
    );
    await Promise.resolve();
    expect(events).toEqual(["ready"]);
    if (outcome === "closed") close();
    finish();
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(events).toEqual(
      outcome === "closed"
        ? ["ready"]
        : outcome === "failed"
          ? ["ready", "invalid", "done"]
          : ["ready", "done"],
    );
  },
);

it("ignores the loading reset if failure handling closes the view", async () => {
  const settled = vi.fn();
  const controller = new AbortController();
  const fail = vi.fn(() => close());
  const close = observeResult(
    Promise.reject(Error("offline")),
    vi.fn(),
    fail,
    { controller, settled },
  );
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(fail).toHaveBeenCalledOnce();
  expect(controller.signal.aborted).toBe(true);
  expect(settled).not.toHaveBeenCalled();
});

describe("status polling", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("uses document visibility, window events and the exact refresh interval until cleanup", () => {
    const tab = new EventTarget();
    const page = new EventTarget();
    vi.stubGlobal("window", tab);
    vi.stubGlobal("document", page);
    try {
      const refresh = vi.fn();
      const fire = () => {
        tab.dispatchEvent(new Event("online"));
        tab.dispatchEvent(new Event("focus"));
        tab.dispatchEvent(new Event("gulunote:captures"));
        page.dispatchEvent(new Event("visibilitychange"));
      };
      const stop = watchRefresh(
        refresh,
        ["online", "focus", "gulunote:captures", "visibilitychange"],
        5000,
      );
      vi.advanceTimersByTime(4999);
      tab.dispatchEvent(new Event("visibilitychange"));
      page.dispatchEvent(new Event("focus"));
      expect(refresh).not.toHaveBeenCalled();
      fire();
      expect(refresh).toHaveBeenCalledTimes(4);
      vi.advanceTimersByTime(1);
      expect(refresh).toHaveBeenCalledTimes(5);
      stop();
      const close = watchRefresh(refresh, ["focus"]);
      fire();
      expect(refresh).toHaveBeenCalledTimes(6);
      close();
      fire();
      vi.advanceTimersByTime(10000);
      expect(refresh).toHaveBeenCalledTimes(6);
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it.each([0, 150, 170, 800])("cancels delayed reads before and after %i ms", async (delay) => {
    let release!: (result: string) => void;
    const load = vi.fn((_signal: AbortSignal) =>
      new Promise<string>((resolve) => { release = resolve; }),
    );
    const apply = vi.fn(), fail = vi.fn(), done = vi.fn();
    const read = () => observeAfter(delay, load, apply, fail, done);
    const cancel = read();
    cancel();
    const close = read();
    if (delay) vi.advanceTimersByTime(delay - 1);
    expect(load).not.toHaveBeenCalled();
    vi.advanceTimersByTime(delay ? 1 : 0);
    expect(load).toHaveBeenCalledOnce();
    const signal = load.mock.calls[0][0];
    expect(signal.aborted).toBe(false);
    close();
    expect(signal.aborted).toBe(true);
    release("stale");
    await vi.runAllTimersAsync();
    expect(apply).not.toHaveBeenCalled();
    expect(fail).not.toHaveBeenCalled();
    expect(done).not.toHaveBeenCalled();
  });

  it("waits for a job response before scheduling, and stops at a terminal state", async () => {
    let resolve!: (state: string) => void;
    const slow = new Promise<string>((done) => (resolve = done));
    const load = vi
      .fn()
      .mockReturnValueOnce(slow)
      .mockResolvedValue("completed");
    const apply = vi.fn();
    const error = vi.fn();
    const dispose = pollStatus(load, apply, error, 1200, aiRunning);
    expect(load).toHaveBeenCalledOnce();
    await vi.advanceTimersByTimeAsync(4000);
    expect(load).toHaveBeenCalledOnce();
    resolve("generating");
    await vi.advanceTimersByTimeAsync(1199);
    expect(apply.mock.calls).toEqual([["generating"]]);
    await vi.advanceTimersByTimeAsync(1);
    expect(apply.mock.calls).toEqual([["generating"], ["completed"]]);
    expect(error.mock.calls).toEqual([[""], [""]]);
    expect(vi.getTimerCount()).toBe(0);
    dispose();
  });

  it("retries a live view after failure, stops a failed job and clears on unmount", async () => {
    const view = vi
      .fn()
      .mockRejectedValueOnce(Error("offline"))
      .mockResolvedValue("ok");
    const failed = vi.fn().mockRejectedValue(Error("failed"));
    const seen = vi.fn();
    const viewError = vi.fn();
    const jobError = vi.fn();
    const closeView = pollStatus(view, seen, viewError, 1500);
    const closeJob = pollStatus(failed, seen, jobError, 1600, () => true);
    await vi.advanceTimersByTimeAsync(1499);
    expect(viewError.mock.calls).toEqual([["offline"]]);
    expect(jobError.mock.calls).toEqual([["failed"]]);
    expect(seen).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(101);
    expect(viewError.mock.calls).toEqual([["offline"], [""]]);
    expect(seen.mock.calls).toEqual([["ok"]]);
    expect(failed).toHaveBeenCalledOnce();
    expect(vi.getTimerCount()).toBe(1);
    closeView();
    closeJob();
    expect(vi.getTimerCount()).toBe(0);
  });

  it.each(["resolve", "reject"])(
    "drops late %s after switching away from an active poll",
    async (outcome) => {
      const apply = vi.fn();
      const error = vi.fn();
      const dispose = pollStatus(
        () =>
          outcome === "resolve"
            ? Promise.resolve("old")
            : Promise.reject(Error("old")),
        apply,
        error,
        1500,
      );
      dispose();
      await vi.advanceTimersByTimeAsync(3000);
      expect(apply).not.toHaveBeenCalled();
      expect(error).not.toHaveBeenCalled();
      expect(vi.getTimerCount()).toBe(0);
    },
  );
});

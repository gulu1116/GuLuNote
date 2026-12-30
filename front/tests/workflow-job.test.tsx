import { act } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { testRoot } from "./react-host";
import { useWorkflowJob } from "../src/hooks/workflow-job";

const app = vi.hoisted(() => ({
  epoch: "old",
  notify: new Set<() => void>(),
  api: vi.fn(),
  write: vi.fn(),
  send: vi.fn(),
}));
vi.mock("../src/data/session", () => ({
  api: app.api,
  write: app.write,
  getLibraryEpoch: () => app.epoch,
  recoveryScope: () => "lib." + app.epoch,
  subscribeSession: (notify: () => void) => {
    app.notify.add(notify);
    return () => { app.notify.delete(notify); };
  },
}));
vi.mock("../src/data/requests", () => ({ writeRecoverable: app.send }));

let root: ReturnType<typeof testRoot>, task: ReturnType<typeof useWorkflowJob>;
const jobs = new Map<string, string>();
function View({ name }: { name: string }) {
  task = useWorkflowJob(name);
  return null;
}
const show = (name = "study.one") => act(async () => root.render(<View name={name} />));
function hold(mock: typeof app.api) {
  let resolve!: (reply: unknown) => void;
  mock.mockReturnValueOnce(new Promise((done) => { resolve = done; }));
  return resolve;
}

beforeEach(() => {
  jobs.clear();
  app.epoch = "old";
  app.api.mockReset().mockImplementation(async (url: string) => ({
    id: url.split("/").pop(), state: "completed",
  }));
  app.write.mockReset().mockResolvedValue({});
  app.send.mockReset();
  vi.stubGlobal("localStorage", {
    getItem: (k: string) => jobs.get(k),
    setItem: (k: string, id: string) => jobs.set(k, id),
  });
  root = testRoot();
});

afterEach(async () => {
  await act(async () => root.unmount());
  vi.unstubAllGlobals();
});

it("keeps late submissions recoverable only in the originating workflow", async () => {
  await show();
  const sent = hold(app.send);
  await act(async () => { void task.start({}); });
  jobs.set("gulunote.workflow.old.study.two", "two");
  await show("study.two");
  expect(task.job?.id).toBe("two");
  await act(async () => sent({ request_id: "one" }));
  expect.soft(task.job?.id).toBe("two");
  expect.soft(app.api).toHaveBeenCalledTimes(1);
  expect(jobs.get("gulunote.workflow.old.study.one")).toBe("one");
  await show();
  expect(task.job?.id).toBe("one");
});

it("replaces the job when the library changes even if the stored request ID is identical", async () => {
  jobs.set("gulunote.workflow.old.study.one", "same");
  jobs.set("gulunote.workflow.new.study.one", "same");
  await show();
  const previous = task;
  const fresh = hold(app.api);
  app.epoch = "new";
  await act(async () => app.notify.forEach((notify) => notify()));
  expect.soft(task.job).toBeUndefined();
  await act(async () => fresh({ id: "same", state: "failed", error: "new library" }));
  expect.soft(task.job?.error).toBe("new library");
  await act(async () => previous.start({}));
  expect(app.send).not.toHaveBeenCalled();
});

it.each(["cancel", "read"])("drops a late %s after another workflow opens", async (step) => {
  jobs.set("gulunote.workflow.old.study.one", "one");
  jobs.set("gulunote.workflow.old.study.two", "two");
  app.api.mockResolvedValueOnce({ id: "one", state: "queued" });
  await show();
  const finish = hold(step === "cancel" ? app.write : app.api);
  await act(async () => { void task.cancel(); });
  await show("study.two");
  expect(task.job?.id).toBe("two");
  await act(async () => finish({ id: "one", state: "cancelled" }));
  expect.soft(task.job?.id).toBe("two");
  expect(app.api).toHaveBeenCalledTimes(step === "cancel" ? 2 : 3);
});

it("keeps a terminal cancellation when the previous running poll returns late", async () => {
  jobs.set("gulunote.workflow.old.study.one", "one");
  vi.useFakeTimers();
  try {
    app.api.mockResolvedValueOnce({ id: "one", state: "queued" });
    await show();
    const older = hold(app.api);
    await act(async () => { await vi.advanceTimersByTimeAsync(1200); });
    app.api.mockResolvedValueOnce({ id: "one", state: "cancelled" });
    await act(async () => task.cancel());
    expect(task.job?.state).toBe("cancelled");
    await act(async () => older({ id: "one", state: "generating" }));
    expect.soft(task.job?.state).toBe("cancelled");
    expect(task.busy).toBe(false);
  } finally {
    vi.useRealTimers();
  }
});

it("keeps the scheduled poll when the cancellation succeeds but the status read fails", async () => {
  vi.useFakeTimers();
  try {
    jobs.set("gulunote.workflow.old.study.one", "one");
    app.api.mockResolvedValueOnce({ id: "one", state: "queued" });
    await show();
    app.api.mockRejectedValueOnce(Error("offline"));
    await act(async () => task.cancel());
    expect(task.error).toBe("offline");
    app.api.mockResolvedValueOnce({ id: "one", state: "cancelled" });
    await act(async () => { await vi.advanceTimersByTimeAsync(1199); });
    expect(app.api).toHaveBeenCalledTimes(2);
    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    expect(task.job?.state).toBe("cancelled");
    expect(task.error).toBe("");
  } finally {
    vi.useRealTimers();
  }
});

it("does not surface a send failure in another workflow", async () => {
  await show();
  let reject!: (error: Error) => void;
  app.send.mockReturnValueOnce(new Promise((_, fail) => { reject = fail; }));
  await act(async () => { void task.start({}); });
  await show("study.two");
  await act(async () => reject(Error("first workflow")));
  expect(task.error).toBe("");
  expect(task.busy).toBe(false);
});

it("keeps a submitted job visible when its recovery key cannot be stored", async () => {
  await show();
  vi.spyOn(localStorage, "setItem").mockImplementation(() => { throw Error("full"); });
  app.send.mockResolvedValueOnce({ request_id: "local" });
  await act(async () => task.start({}));
  expect(task.job?.id).toBe("local");
  expect(task.error).toContain("任务已提交");
  await show("study.two");
  expect(task.error).toBe("");
  expect(task.job).toBeUndefined();
});

import "fake-indexeddb/auto";
import { act } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { Activity } from "../src/pages/Settings";
import { pageRoot, walk } from "./react-host";

const { api, write, reviewHistory, session } = vi.hoisted(() => ({
  api: vi.fn(), write: vi.fn(), reviewHistory: vi.fn(),
  session: { access: "one", listeners: new Set<() => void>() },
}));
vi.mock("../src/data/session", () => ({
  api, write,
  capabilities: () => ({ management: true, settings_batch_v1: true }),
  recoveryScope: () => session.access,
  subscribeSession: (update: () => void) => {
    session.listeners.add(update);
    return () => session.listeners.delete(update);
  },
}));
vi.mock("../src/data/settings", async (load) => ({
  ...(await load<typeof import("../src/data/settings")>()), reviewHistory,
}));
vi.mock("../src/data/context", () => ({ useLibrary: () => ({ mode: "api" }) }));

let root: ReturnType<typeof pageRoot>;
afterEach(async () => {
  if (root) await act(async () => root.unmount());
  vi.useRealTimers();
  vi.unstubAllGlobals();
  expect(session.listeners.size).toBe(0);
});

async function start(paused = false) {
  session.access = "one";
  write.mockReset().mockResolvedValue({});
  reviewHistory.mockReset().mockResolvedValue("confirmed");
  vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
  const pending: ((state: string, fail?: boolean) => void)[] = [];
  api.mockReset().mockImplementation(() => new Promise((resolve, reject) => {
    pending.push((state, fail) => fail
      ? reject(Error(state))
      : resolve({ items: [{
        id: "task", state, created_at: 1,
        type: paused ? "history_prune" : "export",
        last_error: paused ? "PREVIEW_CHANGED" : undefined,
      }] }));
  }));
  let nodes: any[] = [];
  function Screen() {
    nodes = walk(Activity());
    return null;
  }
  root = pageRoot();
  await act(async () => root.render(<Screen />));
  const actions = nodes.find((n) => n.props?.action).props.action;
  const refresh = walk(actions).find((n) => n.props?.title === "刷新任务");
  vi.advanceTimersByTime(1999);
  expect(api).toHaveBeenCalledTimes(1);
  vi.advanceTimersByTime(1);
  await act(async () => refresh.props.onClick());
  expect(api.mock.calls).toEqual(Array(3).fill(["/jobs?limit=100"]));
  return {
    reply: (i: number, state: string, fail = false) => act(async () => pending[i](state, fail)),
    list: () => nodes,
    button: (label: string) => nodes.find((n) => n.props?.children === label).props.onClick,
    error: () => nodes.find((n) => n.props?.retry)?.props.message,
  };
}

it("手动刷新确认已停止后，较早的轮询结果和失败都不能覆盖它", async () => {
  const { reply, list, error } = await start();
  await reply(2, "cancelled");
  await reply(0, "running");
  await reply(1, "迟到的错误", true);
  expect(list()).toContain("已停止");
  expect(list()).not.toContain("停止任务");
  expect(error()).toBe("");
});

it("慢网络仍依次显示每个已返回的结果，迟到的成功不能清除新错误", async () => {
  const { reply, list, error } = await start();
  await reply(0, "pending");
  expect(list()).toContain("等待处理");
  await reply(2, "刷新失败", true);
  await reply(1, "running");
  expect(error()).toBe("刷新失败");
  expect(list()).toContain("等待处理");
  vi.advanceTimersByTime(2000);
  await reply(3, "succeeded");
  expect(error()).toBe("");
  expect(list()).toContain("已完成");
});

const switchAccess = (next: string) => act(async () => {
  session.access = next;
  for (const refresh of session.listeners) refresh();
});

it("drops visible jobs and errors on access change before the next poll", async () => {
  const { reply, list, error } = await start();
  await reply(0, "running");
  await reply(1, "old error", true);
  expect(list()).toContain("停止任务");
  expect(error()).toBe("old error");
  await switchAccess("two");
  expect(list()).not.toContain("停止任务");
  expect(error()).toBe("");
  expect(list()).toContain("正在读取任务…");
  expect(api).toHaveBeenCalledTimes(4);
  await reply(2, "pending");
  expect(list()).not.toContain("等待处理");
  await reply(3, "succeeded");
  expect(list()).toContain("已完成");
  await switchAccess("two");
  expect(api).toHaveBeenCalledTimes(4);
  expect(list()).toContain("已完成");
});

it.each(["ok", "failed"])("ignores an old %s job response before rerender", async (kind) => {
  const { reply, list, error } = await start();
  session.access = "two";
  await reply(2, "pending", kind === "failed");
  expect(list()).not.toContain("等待处理");
  expect(error()).toBe("");
});

it.each(["same", "changed", "returned"])("binds job cancellation to its list (%s)", async (where) => {
  const { reply, button } = await start();
  await reply(0, "running");
  const stop = button("停止任务");
  if (where !== "same") await switchAccess("two");
  if (where === "returned") await switchAccess("one");
  api.mockClear();
  await act(async () => { stop(); });
  if (where === "same") {
    expect(write).toHaveBeenCalledExactlyOnceWith("/jobs/task/cancel");
    expect(api).toHaveBeenCalledExactlyOnceWith("/jobs?limit=100");
  } else {
    expect(write).not.toHaveBeenCalled();
    expect(api).not.toHaveBeenCalled();
  }
});

it.each(["cancel", "review"])("does not start %s from a stale control", async (action) => {
  const { reply, button } = await start(action === "review");
  await reply(0, action === "review" ? "failed" : "pending");
  const run = button(action === "review" ? "按当前上限重新预览清理" : "停止任务");
  session.access = "two";
  await act(async () => { run(); });
  expect(write).not.toHaveBeenCalled();
  expect(reviewHistory).not.toHaveBeenCalled();
});

it.each(["cancel", "review"])("drops old %s results after returning to the same library", async (action) => {
  const { reply, button, error, list } = await start(action === "review");
  await reply(0, action === "review" ? "failed" : "pending");
  let finish!: () => void;
  (action === "review" ? reviewHistory : write).mockImplementation(() =>
    new Promise((resolve, reject) => {
      finish = () => action === "review" ? resolve("old review") : reject(Error("old stop"));
    }),
  );
  await act(async () => {
    button(action === "review" ? "按当前上限重新预览清理" : "停止任务")();
  });
  await switchAccess("two");
  await switchAccess("one");
  api.mockClear();
  await act(async () => finish());
  expect(error()).toBe("");
  expect(list()).not.toContain("old review");
  expect(api).not.toHaveBeenCalled();
});

it.each([
  ["pending", true], ["running", true], ["retry_wait", true],
  ["succeeded", false], ["failed", false], ["needs_confirmation", false],
  ["cancelled", false], ["unknown", false],
] as const)("preserves cancellation for %s", async (state, allowed) => {
  const { reply, list } = await start();
  await reply(2, state);
  expect(list().includes("停止任务")).toBe(allowed);
});

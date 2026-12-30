import "fake-indexeddb/auto";
import { act } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { Activity } from "../src/pages/Settings";
import { pageRoot, walk } from "./react-host";

const api = vi.hoisted(() => vi.fn());
vi.mock("../src/data/session", () => ({ api, capabilities: () => ({}) }));
vi.mock("../src/data/context", () => ({ useLibrary: () => ({ mode: "api" }) }));

let root: ReturnType<typeof pageRoot>;
afterEach(async () => {
  if (root) await act(async () => root.unmount());
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

async function start() {
  vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
  const pending: ((state: string, fail?: boolean) => void)[] = [];
  api.mockReset().mockImplementation(() => new Promise((resolve, reject) => {
    pending.push((state, fail) => fail
      ? reject(Error(state))
      : resolve({ items: [{ id: "task", state, type: "export", created_at: 1 }] }));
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

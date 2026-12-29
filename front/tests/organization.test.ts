import { beforeEach, expect, it, vi } from "vitest";
import { organizeNotes, splitNotes } from "../src/data/organization";
import type { Provider } from "../src/lib/providers";

const { preview, review, send, scope } = vi.hoisted(() => ({
  preview: vi.fn(),
  review: vi.fn(),
  send: vi.fn(),
  scope: vi.fn(),
}));
vi.mock("../src/data/session", () => ({
  recoveryScope: scope,
}));
vi.mock("../src/data/requests", async (load) => ({
  ...(await load<typeof import("../src/data/requests")>()),
  prepareAI: preview,
}));
vi.mock("../src/lib/scope-preview", () => ({ confirmScope: review }));

const provider = { id: "cloud", revision: "8" } as Provider;
const ids = ["n1", "n2", "n3", "n4", "n5"];
const received = vi.fn();
let controller: AbortController;
const run = (notes = ids) =>
  organizeNotes(notes, 2, provider, controller.signal, vi.fn(), received);

beforeEach(() => {
  vi.resetAllMocks();
  controller = new AbortController();
  scope.mockReturnValue("library");
  review.mockResolvedValue(true);
  preview.mockImplementation(async (_, { note_ids }) => ({
    preview: {
      previews: note_ids,
      expires: 100 - Number(note_ids[0].slice(1)),
    },
    send: () => send(note_ids),
  }));
  send.mockImplementation(async (notes) => ({ id: notes[0] }));
});
it("按服务提供的上限分批，保留顺序并去重", () => {
  expect(splitNotes(["a", "a", "", "b", "c", "d"], 3)).toEqual([
    ["a", "b", "c"],
    ["d"],
  ]);
  expect(splitNotes([], 1)).toEqual([]);
  for (const bad of [0, -1, 1.5, Infinity])
    expect(() => splitNotes(ids, bad)).toThrow();
});
it("一次核对所有批次，按顺序交付，采用最早的过期时间", async () => {
  await run();
  expect(review).toHaveBeenCalledTimes(1);
  expect(review.mock.calls[0][0]).toEqual({ previews: ids, expires: 95 });
  expect(preview.mock.calls.map(([, body]) => body.note_ids)).toEqual(
    splitNotes(ids, 2),
  );
  expect(send.mock.calls.map(([notes]) => notes)).toEqual(splitNotes(ids, 2));
  expect(received.mock.calls).toEqual([
    ["n1", ids.slice(0, 2)],
    ["n3", ids.slice(2, 4)],
    ["n5", ["n5"]],
  ]);
});
it("单篇仍先验证当前资料范围，直接分析", async () => {
  await run(["n1"]);
  expect(preview).toHaveBeenCalledOnce();
  expect(review).not.toHaveBeenCalled();
  expect(received).toHaveBeenCalledWith("n1", ["n1"]);
});
it("多批取消后没有发送", async () => {
  review.mockResolvedValue(false);
  await run();
  expect(send).not.toHaveBeenCalled();
});
it("预览缺少资料时不发送任何一批", async () => {
  preview.mockResolvedValueOnce({ preview: { previews: ["n1"] }, send });
  await expect(run()).rejects.toThrow(/预览篇数/);
  expect(send).not.toHaveBeenCalled();
});
it("确认期间更换资料库使全部批次失效", async () => {
  review.mockImplementation(() => {
    scope.mockReturnValue("new");
    return true;
  });
  await expect(run()).rejects.toThrow(/资料库/);
  expect(send).not.toHaveBeenCalled();
});
it("预览期间停止，不显示确认窗口也不提交", async () => {
  preview.mockImplementationOnce(() => {
    controller.abort();
    return { preview: null, send };
  });
  await run();
  expect(preview).toHaveBeenCalledOnce();
  expect(review).not.toHaveBeenCalled();
  expect(send).not.toHaveBeenCalled();
});
it("点击停止时先收下已发送的回执，不发送下一批", async () => {
  send.mockImplementationOnce(async () => {
    controller.abort();
    return { id: "ack" };
  });
  await run();
  expect(send).toHaveBeenCalledOnce();
  expect(received.mock.calls).toEqual([["ack", ids.slice(0, 2)]]);
});
it("中途失败时仅推进已收到回执的笔记", async () => {
  send.mockResolvedValueOnce({ id: "ok" }).mockRejectedValueOnce(Error("断线"));
  await expect(run()).rejects.toThrow(/断线/);
  expect(send).toHaveBeenCalledTimes(2);
  expect(received.mock.calls).toEqual([["ok", ids.slice(0, 2)]]);
});
it("找回上次已成功的回执不再次预览、发送模型请求", async () => {
  preview.mockResolvedValueOnce({
    preview: null,
    send: async () => ({ id: "old" }),
  });
  await run(ids.slice(0, 2));
  expect(review).not.toHaveBeenCalled();
  expect(send).not.toHaveBeenCalled();
  expect(received.mock.calls).toEqual([["old", ids.slice(0, 2)]]);
});

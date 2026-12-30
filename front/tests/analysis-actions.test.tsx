import "fake-indexeddb/auto";
import { act, type ReactNode } from "react";
import { expect, it, vi } from "vitest";
import { AnalysisActions } from "../src/components/AnalysisActions";
import { testRoot, walk } from "./react-host";

const { api, write } = vi.hoisted(() => ({ api: vi.fn(), write: vi.fn() }));
vi.mock("../src/data/session", () => ({
  api,
  write,
  boot: { sections: [{ code: "inbox", root_folder_id: "root" }] },
}));
vi.mock("../src/data/context", () => ({
  useLibrary: () => ({
    reload: vi.fn(),
    notify: vi.fn(),
    data: { folders: [] },
  }),
}));

it("添加建议待办时保留失败重试的操作号，迟到的成功回执不能清除新操作", async () => {
  const root = testRoot();
  const entries = new Map<string, string>();
  vi.stubGlobal("sessionStorage", {
    getItem: (k: string) => entries.get(k) ?? null,
    setItem: (k: string, v: string) => entries.set(k, v),
    removeItem: (k: string) => entries.delete(k),
  });
  let view: ReactNode;
  function Answer() {
    view = AnalysisActions({
      requestId: "answer",
      text: "内容",
      suggestedTitle: "标题",
      items: [{ title: "核对", quote: "依据" }],
      defer: true,
    });
    return null;
  }
  const add = () => walk(view).find((e) => e?.type === "button");
  let complete!: () => void;
  write
    .mockRejectedValueOnce(Object.assign(Error("重试"), { status: 422 }))
    .mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          complete = () => resolve({ id: "task", kind: "task", item_index: 0 });
        }),
    );
  try {
    await act(async () => root.render(<Answer />));
    expect(add().props.children).toBe("添加这项待办");
    await act(async () => add().props.onClick());
    const [key, operation] = [...entries][0];
    expect(key.startsWith("gulunote.action.answer.")).toBe(true);
    await act(async () => add().props.onClick());
    expect(write.mock.calls.map(([, body]) => body.operation_id)).toEqual([
      operation,
      operation,
    ]);
    expect(add().props.disabled).toBe(true);
    entries.set(key, "newer");
    await act(async () => complete());
    expect(add().props.children).toBe("已添加这项待办");
    expect(entries.get(key)).toBe("newer");
  } finally {
    await act(async () => root.unmount());
    vi.unstubAllGlobals();
  }
});

it("已添加状态按建议序号判断，跳转链接保留回执顺序，保存只去除标题两端空白", async () => {
  const root = testRoot();
  vi.stubGlobal("sessionStorage", { getItem: () => null, setItem: vi.fn() });
  write.mockClear().mockResolvedValueOnce({ kind: "note", id: "saved" });
  api.mockResolvedValueOnce({
    items: [
      { entity_id: "third", entity_kind: "task", item_index: 2 },
      { entity_id: "first", entity_kind: "task", item_index: 0 },
    ],
  });
  let view: ReactNode;
  function Answer() {
    view = AnalysisActions({
      requestId: "answer-two",
      text: "  保留正文  ",
      suggestedTitle: "建议",
      items: ["甲", "乙", "丙"].map((title) => ({ title, quote: "原文" })),
    });
    return null;
  }
  const nodes = (type: string) => walk(view).filter((n) => n?.type === type);
  const send = () => {
    const preventDefault = vi.fn();
    nodes("form")[0].props.onSubmit({ preventDefault });
    expect(preventDefault).toHaveBeenCalledTimes(1);
  };
  try {
    await act(async () => root.render(<Answer />));
    const buttons = nodes("button");
    expect(
      buttons.slice(0, 3).map((b) => [b.props.disabled, b.props.children]),
    ).toEqual([
      [true, "已添加这项待办"],
      [false, "添加这项待办"],
      [true, "已添加这项待办"],
    ]);
    expect(walk(view).flatMap((n) => n?.props?.to ?? [])).toEqual([
      "/planner?task=third",
      "/planner?task=first",
    ]);
    await act(async () => buttons[3].props.onClick());
    const title = (value: string) =>
      nodes("input").at(-1).props.onChange({ target: { value } });
    await act(async () => title("　 "));
    await act(async () => send());
    expect(write).not.toHaveBeenCalled();
    await act(async () => title("  甲   乙　"));
    await act(async () => send());
    expect(write).toHaveBeenCalledWith(
      "/ai/requests/answer-two/actions",
      expect.objectContaining({
        body: "  保留正文  ",
        title: "甲   乙",
        folder_id: "root",
        item_index: 0,
      }),
    );
    expect(walk(view).some((n) => n?.props?.to === "/notes/saved")).toBe(true);
  } finally {
    await act(async () => root.unmount());
    vi.unstubAllGlobals();
  }
});

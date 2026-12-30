import "fake-indexeddb/auto";
import { act, type ReactNode } from "react";
import { expect, it, vi } from "vitest";
import { AnalysisActions } from "../src/components/AnalysisActions";
import { testRoot, walk } from "./react-host";

const write = vi.hoisted(() => vi.fn());
vi.mock("../src/data/session", () => ({ write }));
vi.mock("../src/data/context", () => ({
  useLibrary: () => ({ reload: vi.fn(), notify: vi.fn() }),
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

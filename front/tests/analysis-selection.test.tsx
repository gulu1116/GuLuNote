import { act } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { missingTag } from "../src/lib/tags";
import { suggestedSelection, useAnalysisSelection } from "../src/hooks/analysis-selection";
import type { AnalysisResult } from "../src/lib/analysis";
import { testRoot } from "./react-host";

const write = vi.hoisted(() => vi.fn());
vi.mock("../src/data/session", () => ({ write }));

const result = { id: "analysis" } as AnalysisResult;
it("only preselects new tags in bulk, preserving send order and the default folder", () => {
  const analysis = {
    ...result,
    result_json: {
      summary: "", keywords: [],
      tag_suggestions: ["a", "A", "未命名", "a"],
      folder_candidates: [{ folder_id: "work", reason: "test" }],
    },
  };
  expect(suggestedSelection(analysis)).toEqual({ folder: "work", tags: [] });
  const include = missingTag(["A"]);
  expect(suggestedSelection(analysis, include)).toEqual({
    folder: "work", tags: ["a", "未命名", "a"],
  });
  expect(suggestedSelection(result, include)).toEqual({ folder: "", tags: [] });
});

const key = "gulunote.selection." + result.id;
const draft = { revision: "0", selection: { folder: "", tags: [] } };
const changed = vi.fn();
let root: ReturnType<typeof testRoot>;
let fields: ReturnType<typeof useAnalysisSelection>;
let respond: (result: { revision: string }) => void;
function Options() {
  fields = useAnalysisSelection(result, changed, draft);
  return null;
}
const read = () => JSON.parse(localStorage.getItem(key) || "null");
const choose = (folder: string) =>
  act(async () => fields.change({ folder, tags: [folder] }));
const ack = (revision: string) => act(async () => respond({ revision }));

beforeEach(async () => {
  const entries = new Map();
  vi.stubGlobal("localStorage", {
    getItem: (k: string) => entries.get(k) ?? null,
    setItem: (k: string, v: string) => entries.set(k, v),
    removeItem: (k: string) => entries.delete(k),
  });
  changed.mockClear();
  write.mockReset().mockImplementation(
    () =>
      new Promise((resolve) => {
        respond = resolve;
      }),
  );
  root = testRoot();
  await act(async () => root.render(<Options />));
});

afterEach(async () => {
  await act(async () => root.unmount());
  vi.unstubAllGlobals();
});

it("前两次请求依次发送时始终可找回第三次选择", async () => {
  await choose("A");
  await choose("B");
  await choose("C");
  const latest = read();
  expect(latest.selection).toEqual({ folder: "C", tags: ["C"] });
  expect(write).toHaveBeenCalledTimes(1);
  await ack("1");
  expect(write).toHaveBeenCalledTimes(2);
  expect(read()).toEqual(latest);
  await ack("2");
  expect(read()).toEqual({ ...latest, expected_revision: "2" });
  expect(
    write.mock.calls.map(([, p]) => [p.selection.folder, p.expected_revision]),
  ).toEqual([
    ["A", "0"],
    ["B", "1"],
    ["C", "2"],
  ]);
  await ack("3");
  expect(read()).toBeNull();
});

it("排队写入和回执不能替换另一窗口已保存的待交选择", async () => {
  await choose("A");
  await choose("B");
  const other = {
    selection: { folder: "other", tags: [] },
    expected_revision: "0",
    operation_id: "other-window",
  };
  localStorage.setItem(key, JSON.stringify(other));
  await ack("1");
  expect(read()).toEqual(other);
  await ack("2");
  expect(read()).toEqual(other);
  await act(async () => root.render(null));
  await act(async () => root.render(<Options />));
  expect(changed).toHaveBeenLastCalledWith(other.selection);
  expect(write).toHaveBeenLastCalledWith(
    "/ai/analyses/analysis/selection",
    other,
    "PUT",
    undefined,
    true,
  );
  await ack("3");
  expect(read()).toBeNull();
});

it("旧草稿沿用原操作号和版本，发生冲突时保留本地选择", async () => {
  const old = {
    operation_id: "previous",
    expected_revision: "7",
    selection: { folder: "old", tags: ["保留"] },
  };
  await act(async () => root.render(null));
  localStorage.setItem(key, JSON.stringify(old));
  write.mockRejectedValueOnce(new Error("conflict"));
  await act(async () => root.render(<Options />));
  expect(changed).toHaveBeenLastCalledWith(old.selection);
  expect(write.mock.calls[0][1]).toEqual(old);
  expect(fields.error).toBe("conflict");
  expect(read()).toEqual(old);
});

it("浏览器拒绝访问本地草稿时仍用前一次回执提交选择", async () => {
  await choose("A");
  const denied = () => {
    throw Error("blocked");
  };
  vi.stubGlobal("localStorage", { getItem: denied, setItem: denied });
  await choose("B");
  await ack("1");
  expect(write.mock.calls[1][1]).toMatchObject({
    selection: { folder: "B", tags: ["B"] },
    expected_revision: "1",
  });
  await ack("2");
});

it("单次选中只写一次本地副本，上一笔失败不阻塞后续提交", async () => {
  const store = vi.spyOn(localStorage, "setItem");
  write.mockRejectedValueOnce(new Error("offline"));
  await choose("A");
  expect(store).toHaveBeenCalledTimes(1);
  expect(fields.error).toBe("offline");
  expect(read().selection.folder).toBe("A");
  await choose("B");
  expect(store).toHaveBeenCalledTimes(2);
  expect(write.mock.calls[1][1]).toEqual(read());
  expect(read().expected_revision).toBe("0");
  await ack("1");
  expect(fields.error).toBe("");
  expect(read()).toBeNull();
});

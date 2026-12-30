import { expect, it } from "vitest";
import { toggleSelection } from "../src/pages/note-list";

const rows = ["a", "b", "c", "d"].map((id) => ({ id, revision: 7 }));
const snapshot = {
  ids: ["a", "b", "c", "off-page"],
  selectionId: "all",
  revisions: { a: "2", b: "3", c: "4", "off-page": "5" },
};

it("跨页全选后取消再勾选，使用原始修订和原有页外选择", () => {
  const removed = toggleSelection(rows, snapshot, "b", false)!;
  expect(removed.ids).toEqual(["a", "c", "off-page"]);
  expect(removed.selectionId).toBe("all");
  const again = toggleSelection(rows, removed, "b", false)!;
  expect(again.selectionId).toBe("all");
  expect(again.ids).toContain("b");
  expect(again.revisions.b).toBe("3");
  expect(again.revisions).toEqual(snapshot.revisions);
});

it("不会把新增的匹配项混入已有批量预览", () => {
  expect(toggleSelection(rows, snapshot, "d", false)).toBeUndefined();
  expect(
    toggleSelection(rows, { ...snapshot, anchor: "b" }, "d", true),
  ).toBeUndefined();
});

it("Shift 向上连选保留起点和之前选中的修订", () => {
  const range = toggleSelection(
    rows,
    { ids: ["c"], anchor: "c", revisions: { c: "1" } },
    "a",
    true,
  )!;
  expect(range.anchor).toBe("c");
  expect(range.revisions).toEqual({ a: "7", b: "7", c: "1" });
  expect(new Set(range.ids)).toEqual(new Set(["a", "b", "c"]));
});

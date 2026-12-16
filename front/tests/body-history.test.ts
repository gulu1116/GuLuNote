import { expect, it } from "vitest";
import { getSchema } from "@tiptap/core";
import { BodyHistory, mapRange } from "../src/lib/body-history";
import { richDocument, richExtensions } from "../src/lib/rich-document";

it("maps a second identical selection and caret between source and the actual rich schema without edits", () => {
  const raw = "# 标题\r\n\r\n**重复**\r\n\r\n重复正文";
  const model = richDocument(raw),
    doc = getSchema(richExtensions).nodeFromJSON(model.content);
  const from = raw.lastIndexOf("重复");
  for (const to of [from, from + 2]) {
    const range = mapRange(doc, raw, { from, to }, true)!;
    expect(doc.textBetween(range.from, range.to)).toBe(raw.slice(from, to));
    expect(mapRange(doc, raw, range, false)).toEqual({ from, to });
  }
  expect(model.serialize(model.content)).toBe(raw);
  expect(mapRange(doc, raw, { from: 0, to: 1 }, true)).toBeUndefined();
});
it("shares undo across mode boundaries, groups IME input and invalidates abandoned redo", () => {
  const stack = new BodyHistory();
  const a = { body: "a", from: 0, to: 1 },
    b = { body: "b", from: 1, to: 1 },
    c = { body: "中文", from: 2, to: 2 };
  stack.record(a, false);
  stack.record(b, true);
  stack.record({ ...b, body: "中" }, true);
  stack.finishComposition();
  expect(stack.step(c, false)).toEqual(b);
  expect(stack.step(b, false)).toEqual(a);
  expect(stack.step(a, true)).toEqual(b);
  stack.record(b, false);
  expect(stack.canRedo).toBe(false);
  expect(new BodyHistory().canUndo).toBe(false);
});

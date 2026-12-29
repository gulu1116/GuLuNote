import { expect, it } from "vitest";
import { getSchema } from "@tiptap/core";
import { BodyHistory, selectedText, selectionMap } from "../src/lib/body-history";
import { richDocument, richExtensions } from "../src/lib/rich-document";

it("keeps the exact prefix of the second match for rewriting, including raw line breaks", () => {
  const text = "重复🦉片段";
  const prefix = "星光🙂甲\r\n" + text + "\r";
  const body = prefix + text + "\n尾段";
  const from = prefix.length;
  expect(selectedText(body, from, from + text.length)).toEqual({
    from,
    to: from + text.length,
    text,
    prefix,
  });
  expect(selectedText(body, from, from)).toBeNull();
});

it("maps a second identical selection and caret between source and the actual rich schema without edits", () => {
  const raw = "# 标题\r\n\r\n**重复**\r\n\r\n重复正文";
  const model = richDocument(raw),
    doc = getSchema(richExtensions).nodeFromJSON(model.content);
  const map = selectionMap(doc, raw);
  const from = raw.lastIndexOf("重复");
  for (const to of [from, from + 2]) {
    const range = map({ from, to }, true)!;
    expect(doc.textBetween(range.from, range.to)).toBe(raw.slice(from, to));
    expect(map(range, false)).toEqual({ from, to });
  }
  expect(model.serialize(model.content)).toBe(raw);
  expect(map({ from: 0, to: 1 }, true)).toBeUndefined();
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

it("uses the next text for a caret and the previous text for a selection end", () => {
  const raw = "甲**乙**丙";
  const doc = getSchema(richExtensions).nodeFromJSON(richDocument(raw).content);
  const map = selectionMap(doc, raw);
  expect(map({ from: 1, to: 2 }, false)).toEqual({ from: 0, to: 1 });
  expect(map({ from: 2, to: 2 }, false)).toEqual({ from: 3, to: 3 });
  expect(map({ from: 2, to: 3 }, false)).toEqual({ from: 3, to: 4 });
  expect(map({ from: 3, to: 3 }, false)).toEqual({ from: 6, to: 6 });
  expect(map({ from: 4, to: 5 }, true)).toBeUndefined();
  expect(selectionMap(doc, "甲丙")({ from: 3, to: 4 }, false)).toBeUndefined();
});

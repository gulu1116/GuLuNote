import { expect, it } from "vitest";
import { referencedNotes } from "../src/lib/note-links";

it("反向引用包含引用式链接，排除代码和未使用的定义", () => {
  const id = "c0ae316a-032a-4b79-8c2c-59d607c8ca10";
  expect([...referencedNotes(`[正文](note:${id})`)]).toEqual([id]);
  expect([
    ...referencedNotes(`[正文][reference]\n\n[reference]: note:${id}`),
  ]).toEqual([id]);
  expect(
    referencedNotes(
      `\`[例子](note:${id})\`\n\n~~~md\n[例子](note:${id})\n~~~\n\n[unused]: note:${id}`,
    ).size,
  ).toBe(0);
});

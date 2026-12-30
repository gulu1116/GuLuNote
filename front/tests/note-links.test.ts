import { expect, it } from "vitest";
import { referencedNotes } from "../src/lib/markdown-links";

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

import { autoLink, shortcut } from "../src/lib/writing-commands";
import { richDocument } from "../src/lib/rich-document";
it("leaves code, IME, escaped marks and ordinary slashes untouched", () => {
  expect(shortcut("[", "[", false, false)).toBe("reference");
  expect(shortcut("", "/", false, false)).toBe("block");
  expect(shortcut("\\[", "[", false, false)).toBeUndefined();
  expect(shortcut("[", "[", false, true)).toBeUndefined();
  expect(shortcut("x", "/", false, false)).toBeUndefined();
  expect(shortcut("", "/", true, false)).toBeUndefined();
  const id = "5d59c628-057c-42ae-98dd-3d16c8aa80c5";
  const link = autoLink(id, "[目标]");
  expect(referencedNotes(link).has(id)).toBe(true);
  expect(richDocument(link).serialize(richDocument(link).content)).toBe(link);
});

it("recognizes autolinks, escaped colons and entities without a literal scheme", () => {
  const id = "12345678-1234-4123-8123-123456789abc";
  for (const text of [
    "<note:" + id + ">",
    "[x](note\\:" + id + ")",
    "[x][ref]\n\n[ref]: &#110;&#111;&#116;&#101;&#58;" + id,
  ])
    expect([...referencedNotes(text)]).toEqual([id]);
});

it("resolves later definitions in link order without carrying over the previous note", () => {
  const first = "00000000-0000-4000-8000-000000000001";
  const second = "00000000-0000-4000-8000-000000000002";
  const source = [
    "[a][label] [b](note:" + second + ") [c][label] ![image][ignored]",
    "",
    "[label]: note:" + first,
    "[ignored]: note:00000000-0000-4000-8000-000000000003",
  ].join("\n");
  expect([...referencedNotes(source)]).toEqual([first, second]);
  expect([...referencedNotes("[a][label]")]).toEqual([]);
  expect([...referencedNotes("[link](&#110;ote:" + second + ")")]).toEqual([
    second,
  ]);
});

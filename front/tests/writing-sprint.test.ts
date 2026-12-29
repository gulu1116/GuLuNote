import { expect, test } from "vitest";
import { advance, wordCount, type Sprint } from "../src/writing/count";

test("visible text and live count exclude formatting, files and fenced examples", () => {
  expect(wordCount("验证 API 2 次")).toBe(4);
  expect(
    wordCount("# 草稿 [文](https://site/) ![图](asset:1)\n\n~~~\nabc\n~~~"),
  ).toBe(3);
  expect(wordCount("文".repeat(1247))).toBe(1247);
  for (let i = 0; i < 2; i++) {
    expect(wordCount("漢字かな한글𠮷𲎯 abc 1 23")).toBe(10);
    expect(wordCount("👩‍💻📆🐈")).toBe(0);
    expect(wordCount("1. 标题\n\nCafé 42! [引用](https://a.b)")).toBe(5);
  }
});

test("deletion preserves sprint gains and expiry stops further changes", () => {
  const s: Sprint = {
    start: 0,
    end: 500,
    baseline: 0,
    target: 500,
    status: "写作中",
    added: 0,
  };
  const full = "文".repeat(100),
    shorter = full.slice(0, 70);
  const first = advance(s, "", full, 1);
  expect(advance(first, full, shorter, 100).added).toBe(100);
  expect(advance(first, shorter, full, 500)).toMatchObject({
    status: "已到时",
    final: 70,
    added: 100,
  });
});

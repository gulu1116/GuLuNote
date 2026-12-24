import { expect, it } from "vitest";
import { backlinkRange, backlinkURL } from "../src/lib/backlink";

it("opens only the indicated repeated reference on its actual CRLF line", () => {
  const prefix = "长".repeat(390) + "😀";
  const match = "[旧名][id]";
  const head = "# 标题\r\n\r\n前一行\r\n" + prefix + match + " ";
  const body = head + match + "\r\n" + match;
  const hit = {
    line: 4,
    column: prefix.length + match.length + 1,
    match,
    excerpt: "上下文",
    heading: "标题",
  };
  const url = new URL(backlinkURL("source", "3", hit), "http://localhost");
  expect(url.pathname).toBe("/notes/source");
  expect(backlinkRange(body, "3", url.searchParams)).toEqual({
    from: head.length,
    to: head.length + match.length,
  });
  expect(backlinkRange(body, "4", url.searchParams)).toBeNull();
  expect(
    backlinkRange(head + "变动\r\n" + match, "3", url.searchParams),
  ).toBeNull();
  url.searchParams.set("column", "-1");
  expect(backlinkRange(body, "3", url.searchParams)).toBeNull();
  expect(
    backlinkRange(body, "3", new URLSearchParams("highlight=标题")),
  ).toBeUndefined();
});

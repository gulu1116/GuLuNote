import { expect, it } from "vitest";
import {
  richDocument,
  parseRichDocument,
  serializeRichDocument,
} from "../src/lib/rich-document";
it("edits normal rich content without deleting complex Markdown", () => {
  const raw =
    "---\ntitle: keep\n---\n\n# Heading\n\n- **bold**\n- second\n\n$$\na+b\n$$\n\n```mermaid\ngraph TD; A-->B\n```\n\n<details>raw</details>\n\n![asset](asset:123)\n\nText[^x]\n\n[^x]: footnote";
  const model = richDocument(raw);
  expect(model.serialize(model.content)).toBe(raw);
  model.content.content!.push({
    type: "paragraph",
    content: [{ type: "text", text: "added" }],
  });
  const edited = model.serialize(model.content);
  for (const keep of [
    "title: keep",
    "**bold**",
    "a+b",
    "graph TD; A-->B",
    "<details>raw</details>",
    "![asset](asset:123)",
    "Text[^x]",
    "[^x]: footnote",
    "added",
  ])
    expect(edited).toContain(keep);
});
it("lists, task state, table cells, links and fenced code remain editable", () => {
  const raw =
    "# Title\n\n- [x] Done\n- [ ] Open\n\n1. one\n2. two\n\n| A | B |\n|---|---|\n| c | d |\n\n[link](https://example.com) and `x`\n\n```js\nlet x = 1;\n```";
  const doc = parseRichDocument(raw);
  const kinds = doc.content!.map((n) => n.type);
  expect(kinds).toEqual([
    "heading",
    "taskList",
    "orderedList",
    "table",
    "paragraph",
    "codeBlock",
  ]);
  const text = serializeRichDocument(doc);
  expect(text).toMatch(/\| c\s+\| d\s+\|/);
  for (const keep of [
    "[x] Done",
    "[ ] Open",
    "https://example.com",
    "let x = 1;",
    "`x`",
  ])
    expect(text).toContain(keep);
});

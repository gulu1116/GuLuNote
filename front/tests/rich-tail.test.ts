import { getSchema } from "@tiptap/core";
import { expect, it } from "vitest";
import {
  richDocument,
  richExtensions,
  serializeRichDocument,
} from "../src/lib/rich-document";

const schema = getSchema(richExtensions);

function editFirstParagraph(raw: string) {
  const model = richDocument(raw);
  const doc = schema.nodeFromJSON(model.content).toJSON();
  doc.content[0].content[0].text = "真实修改后的段落";
  // Tiptap's trailingNode extension adds a caret target after non-paragraph blocks.
  doc.content.push({ type: "paragraph" });
  return { model, doc };
}

for (const block of [
  "```python\nprint('保持代码')\n```",
  "![图](asset:123)",
  "$$\nx^2\n$$",
]) {
  it.each(["", "\n", "\r\n", "\n\n\n"])(
    "keeps the untouched ending after " + block + " and %j",
    (ending) => {
      const raw = "简单段落\n\n" + block + ending;
      const { model, doc } = editFirstParagraph(raw);
      expect(model.serialize(doc)).toBe(
        raw.replace("简单段落", "真实修改后的段落"),
      );
      expect(doc.content.at(-1)).toEqual({ type: "paragraph" });
      doc.content[0].content[0].text = "简单段落";
      expect(model.serialize(doc)).toBe(raw);
    },
  );
}

it("keeps user input and additional blank paragraphs after a code block", () => {
  const raw = "简单段落\n\n```js\nf()\n```\n";
  const { model, doc } = editFirstParagraph(raw);
  doc.content.push({
    type: "paragraph",
    content: [{ type: "text", text: "另起一段" }],
  });
  expect(model.serialize(doc)).toContain("另起一段");
  doc.content.at(-1).content = undefined;
  expect(model.serialize(doc)).toBe(serializeRichDocument(doc));
  expect(model.serialize(doc)).toContain("\n\n\n\n");
});

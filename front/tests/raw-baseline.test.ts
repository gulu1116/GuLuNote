import { it, expect } from "vitest";
import { readFileSync, readdirSync } from "node:fs";
import { createHash } from "node:crypto";
import { richDocument } from "../src/lib/rich-document";
import { referencedNotes } from "../src/lib/markdown-links";
const dir = new URL("../../contracts/markdown-fixtures/", import.meta.url);
const hashes = JSON.parse(readFileSync(new URL("sha256.json", dir), "utf8"));
for (const f of readdirSync(dir).filter((f) => f.endsWith(".md"))) {
  const raw = readFileSync(new URL(f, dir), "utf8");
  it("raw roundtrip " + f, () => {
    expect(createHash("sha256").update(raw).digest("hex")).toBe(hashes[f]);
    expect(richDocument(raw).serialize(richDocument(raw).content)).toBe(raw);
  });
  it(
    "retains rich structure and note links after adding a paragraph " + f,
    () => {
      const model = richDocument(raw);
      const original = model.content.content!;
      const edited = model.serialize({
        type: "doc",
        content: [
          ...original,
          { type: "paragraph", content: [{ type: "text", text: "新增段落" }] },
        ],
      });
      const after = richDocument(edited).content.content!;
      expect(edited).toContain("新增段落");
      expect(referencedNotes(edited)).toEqual(referencedNotes(raw));
      if (raw.trim())
        expect(after.slice(0, -1).map((n) => n.type)).toEqual(
          original.map((n) => n.type),
        );
      for (const node of original)
        if (node.type === "rawMarkdown")
          expect(edited).toContain(node.attrs!.source);
    },
  );
}

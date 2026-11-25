import { it, expect } from "vitest";
import { readFileSync, readdirSync } from "node:fs";
import { richDocument } from "../src/lib/rich-document";
const dir = new URL("../../contracts/markdown-fixtures/", import.meta.url);
for (const f of readdirSync(dir).filter((f) => f.endsWith(".md")))
  it("raw roundtrip " + f, () => {
    const raw = readFileSync(new URL(f, dir), "utf8");
    expect(richDocument(raw).serialize(richDocument(raw).content)).toBe(raw);
  });

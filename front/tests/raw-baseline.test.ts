import { it, expect } from "vitest";
import { readFileSync, readdirSync } from "node:fs";
import { splitBlocks } from "../src/components/RichEditor";
const dir = new URL("../../contracts/markdown-fixtures/", import.meta.url);
for (const f of readdirSync(dir).filter((f) => f.endsWith(".md")))
  it("raw roundtrip " + f, () => {
    const raw = readFileSync(new URL(f, dir), "utf8");
    expect(
      splitBlocks(raw)
        .map((b) => b.raw)
        .join(""),
    ).toBe(raw);
  });

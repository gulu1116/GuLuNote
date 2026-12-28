import { expect, it } from "vitest";
import { execFileSync } from "node:child_process";
import {
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

it("离线清单只排除根目录的 sw.js，保留文件名以 sw.js 结尾的脚本", () => {
  const cwd = mkdtempSync(join(tmpdir(), "gulunote-shell-"));
  try {
    const dist = join(cwd, "dist");
    mkdirSync(join(dist, "assets"), { recursive: true });
    for (const file of [
      "index.html",
      "sw.js",
      "assets/RichEditor-hashsw.js",
      "assets/sw.js",
    ]) {
      writeFileSync(join(dist, file), file);
    }
    execFileSync(
      process.execPath,
      [fileURLToPath(new URL("../scripts/generate-sw.mjs", import.meta.url))],
      { cwd },
    );
    const worker = readFileSync(join(dist, "sw.js"), "utf8");
    expect(worker).toContain('"/assets/RichEditor-hashsw.js"');
    expect(worker).toContain('"/assets/sw.js"');
    expect(worker).not.toContain('"/sw.js"');
  } finally {
    rmSync(cwd, { recursive: true, force: true });
  }
});

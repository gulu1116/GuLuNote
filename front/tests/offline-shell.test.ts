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

it("构建失败时继续提供旧版本，成功后入口和离线清单只指向新资源", () => {
  const cwd = mkdtempSync(join(tmpdir(), "gulunote-publish-"));
  const dist = join(cwd, "dist");
  const build = () =>
    execFileSync(
      process.execPath,
      [fileURLToPath(new URL("../scripts/build.mjs", import.meta.url))],
      { cwd, stdio: "pipe" },
    );
  try {
    const html = join(dist, "index.html");
    const worker = join(dist, "sw.js");
    const input = join(cwd, "main.js");
    writeFileSync(
      join(cwd, "index.html"),
      '<script type="module" src="./main.js"></script>',
    );
    writeFileSync(input, 'console.log("first")');
    build();
    const first = readFileSync(html, "utf8");
    const firstWorker = readFileSync(worker, "utf8");
    const old = first.match(/src="([^"]+.js)"/)![1];
    writeFileSync(input, "invalid javascript (");
    expect(build).toThrow();
    expect(readFileSync(html, "utf8")).toBe(first);
    expect(readFileSync(worker, "utf8")).toBe(firstWorker);
    expect(readFileSync(join(dist, old), "utf8")).toContain("first");
    writeFileSync(input, 'console.log("second")');
    build();
    const next = readFileSync(html, "utf8").match(/src="([^"]+.js)"/)![1];
    expect(next).not.toBe(old);
    expect(readFileSync(join(dist, next), "utf8")).toContain("second");
    expect(readFileSync(worker, "utf8")).toContain(next);
    expect(readFileSync(worker, "utf8")).not.toContain(old);
    expect(() => readFileSync(join(dist, old))).toThrow();
  } finally {
    rmSync(cwd, { recursive: true, force: true });
  }
}, 20000);

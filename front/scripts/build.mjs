import { execFileSync } from "node:child_process";
import {
  mkdirSync,
  mkdtempSync,
  readdirSync,
  renameSync,
  rmSync,
} from "node:fs";
import { dirname, join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { build } from "vite";

const live = resolve("dist");
const assets = join(live, "assets");
mkdirSync(assets, { recursive: true });
// Stage on the same filesystem so each rename replaces a file atomically.
const stage = mkdtempSync(join(live, ".incoming-"));
try {
  await build({ build: { outDir: stage } });
  execFileSync(
    process.execPath,
    [fileURLToPath(new URL("./generate-sw.mjs", import.meta.url)), stage],
    { stdio: "inherit" },
  );

  // Never expose an entry point before its chunks. An interrupted build keeps
  // the previous shell intact, and previous assets remain until the switch.
  const entries = ["index.html", "sw.js"];
  const retired = new Set(
    readdirSync(assets).filter((name) => /-[\w-]{8}\.(js|css)$/.test(name)),
  );
  for (const item of readdirSync(stage, {
    recursive: true,
    withFileTypes: true,
  })) {
    if (!item.isFile()) continue;
    const from = join(item.parentPath, item.name);
    const path = relative(stage, from);
    if (entries.includes(path)) continue;
    const to = join(live, path);
    mkdirSync(dirname(to), { recursive: true });
    renameSync(from, to);
    if (dirname(to) === assets) retired.delete(item.name);
  }
  for (const path of entries) renameSync(join(stage, path), join(live, path));
  for (const name of retired) rmSync(join(assets, name), { force: true });
} finally {
  rmSync(stage, { recursive: true, force: true });
}

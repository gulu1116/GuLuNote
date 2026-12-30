import { readFileSync } from "node:fs";
import { expect, it } from "vitest";

it("第三方说明与锁定的直接运行依赖一致", () => {
  const { packages } = JSON.parse(readFileSync("package-lock.json", "utf8"));
  const expected = Object.keys(packages[""].dependencies).map((name) => {
    const { version, license } = packages["node_modules/" + name];
    return `| \`${name}\` | ${version} | ${license} |`;
  });
  const rows = readFileSync("THIRD_PARTY_NOTICES.md", "utf8")
    .split(/\r?\n/)
    .filter((line) => line.startsWith("| `"));
  expect(rows.sort()).toEqual(expected.sort());
});

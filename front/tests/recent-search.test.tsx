import "fake-indexeddb/auto";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { Search } from "../src/pages/Search";

vi.mock("../src/data/context", () => ({
  useLibrary: () => ({ data: { folders: [], notes: [], assets: [] } }),
}));

afterEach(() => vi.unstubAllGlobals());

it.each([
  ["null", []],
  ["{}", []],
  ['"not a list"', []],
  ['["星空", {}, null, "日记"]', ["星空", "日记"]],
  ['["星空", "日记"]', ["星空", "日记"]],
  ["[", []],
] as const)("keeps search available with local history %s", (raw, expected) => {
  const setItem = vi.fn();
  vi.stubGlobal("localStorage", {
    getItem: (key: string) => (key === "gulunote.searches" ? raw : null),
    setItem,
  });
  const html = renderToStaticMarkup(
    <MemoryRouter>
      <Search />
    </MemoryRouter>,
  );
  expect(html).toContain("搜索笔记");
  const terms = [...html.matchAll(/<button class="tag">([^<]*)<\/button>/g)];
  expect(terms.map((m) => m[1])).toEqual(expected);
  expect(html.includes("recent-searches")).toBe(Boolean(expected.length));
  expect(setItem).not.toHaveBeenCalled();
});

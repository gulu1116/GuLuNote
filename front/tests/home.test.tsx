import "fake-indexeddb/auto";
import { expect, it, vi } from "vitest";
import { MemoryRouter } from "react-router-dom";
import { renderToStaticMarkup } from "react-dom/server";
import { defaultPreferences } from "../src/data/types";

function sample() {
  const rows = (pin: boolean) =>
    Array.from({ length: 6 }, (_, i) => ({
      id: (pin ? "p" : "r") + i,
      title: "note " + i,
      is_pinned: pin,
      tags: [],
      folder_id: "child",
      folder_path: ["parent", "hidden"],
      section_id: "work",
      revision: "2",
      updated_at: "2026-01-01T00:00:00Z",
      content_updated_at: "2025-12-15T00:00:00Z",
      content_inferred: i === 0,
      created_at: "2026-01-01T00:00:00Z",
    }));
  return {
    sections: [{ code: "work", id: "work", root_folder_id: "root" }],
    page: {
      library_id: "lib",
      library_epoch: "epoch",
      tree_revision: "1",
      pinned: rows(true),
      recent: rows(false),
      totals: { recent: 46, pinned: 9, inbox: 35 },
    },
  };
}

it("renders both six-ID panels and complete counts without relying on cached rows or folders", async () => {
  const { page, sections } = sample();
  const data = {
    notes: [],
    folders: [],
    assets: [],
    tasks: [],
    versions: [],
    preferences: defaultPreferences,
  };
  vi.doMock("../src/data/context", () => ({ useLibrary: () => ({ data }) }));
  const { HomeContent } = await import("../src/pages/Home");
  const { readHome } = await import("../src/data/listing");
  const { local } = await import("../src/data/note-cache");
  const db = await local;
  await db.put(
    "state",
    { epoch: page.library_epoch, cursor: "keep" },
    "sync_cursor",
  );
  await db.put("state", { epoch: page.library_epoch, data }, "cache");
  await db.put("drafts", { body: "in-progress" }, "active");
  const calls: string[] = [];
  vi.stubGlobal("fetch", async (url: string) => {
    calls.push(url);
    if (url.endsWith("/bootstrap"))
      return Response.json({
        data: {
          sections,
          tree_revision: page.tree_revision,
          library_id: page.library_id,
          library_epoch: page.library_epoch,
        },
      });
    if (url.endsWith("/notes?home=true")) return Response.json({ data: page });
    throw Error(url);
  });
  const result = await readHome();
  expect(calls).toEqual(["/api/v1/bootstrap", "/api/v1/notes?home=true"]);
  const html = renderToStaticMarkup(
    <MemoryRouter>
      <HomeContent dashboard={result} notice="等待" />
    </MemoryRouter>,
  );
  const ids = Array.from(html.matchAll(/data-note-id="([^"]+)"/g), (m) => m[1]);
  expect(ids).toEqual([...page.recent, ...page.pinned].map((r) => r.id));
  expect(ids).toHaveLength(12);
  expect(html).toContain("parent / hidden");
  expect(result.recent[0].updatedAt).toBe("2025-12-15T00:00:00Z");
  expect(result.pinned[0].updatedAt).toBe("2026-01-01T00:00:00Z");
  expect(html.match(/按历史更新时间回填/g)).toHaveLength(1);
  expect(html).toContain("<small>46</small>");
  expect(html).toContain("<small>9</small>");
  expect(html).not.toContain("待整理笔记");
  expect(html).not.toContain('href="/inbox"');
  expect(html).toContain('href="/library"');
  expect(html.indexOf("今日行动")).toBeLessThan(html.indexOf("最近笔记"));
  expect(html).toContain('aria-label="调整工作台"');
  page.pinned = [];
  await expect(readHome()).rejects.toThrow("不完整");
  page.recent = [];
  page.totals = { recent: 0, pinned: 0, inbox: 0 };
  expect((await readHome()).totals?.recent).toBe(0);
  expect((await db.get("state", "sync_cursor")).cursor).toBe("keep");
  expect((await db.get("state", "cache")).data).toEqual(data);
  expect((await db.get("drafts", "active")).body).toBe("in-progress");
  vi.unstubAllGlobals();
});

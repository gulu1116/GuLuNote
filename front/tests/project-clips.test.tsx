import "fake-indexeddb/auto";
import { expect, it, vi } from "vitest";
import { MemoryRouter } from "react-router-dom";
import { renderToStaticMarkup } from "react-dom/server";
import { Clippings } from "../src/resources/Clippings";
import type { Controls } from "../src/resources/model";
import { Detail } from "../src/projects/Detail";
import type { Project, Board } from "../src/projects/model";

vi.mock("../src/data/session", () => ({
  capabilities: () => ({ clips_enabled: true }),
}));

it("keeps unread and reading links directly accessible before opening clip filters", () => {
  const data = {
    projects: [],
    enabled: { projects: true, views: true, clips: true },
    notes: [],
    tasks: [],
    outcomes: [],
    files: [],
    views: [],
    groups: [],
    collections: [],
    areas: [],
    links: [],
    stars: [],
    clips: ["unread", "reading", "read", "archived"].map((status) => ({
      title: status,
      id: status,
      status,
      archived: status === "archived",
      media: "文章",
      url: "",
      author: "",
      derived: [],
      progress: "",
      revision: 1,
      created_at: "2026-12-21",
      tags: [],
    })),
  };
  const c: Controls = { data, busy: false, save: vi.fn(), refresh: vi.fn() };
  const html = renderToStaticMarkup(
    <MemoryRouter>
      <Clippings c={c} />
    </MemoryRouter>,
  );
  expect(html).toContain('href="/resources/clips/unread"');
  expect(html).toContain('href="/resources/clips/reading"');
  expect(html).not.toContain('href="/resources/clips/read"');
  expect(html).not.toContain('href="/resources/clips/archived"');
  expect(html).toContain("搜索剪藏");
  expect(html).not.toContain("随机阅读");
  expect(html).not.toContain("全部载体");
});

it("keeps the project completion deep link while leaving secondary actions out of the daily view", () => {
  const p = {
    id: "p",
    title: "春季阅读",
    status: "Doing",
    milestones: [],
    revision: 1,
    description: "",
    next_step: "",
  } satisfies Project;
  const b = {
    projects: [p],
    areas: [],
    tasks: [],
    notes: [],
    clips: [],
    cards: [],
    deliveries: [],
    links: [],
    fields: [],
    values: [],
    enabled: true,
    relations: [],
    today: "2026-12-21",
    proof: {
      library_id: "lib",
      library_epoch: "epoch",
      authorization_version: "1",
      revision: "1",
      edit_token: "test",
      id: "board",
    },
  } satisfies Board;
  const show = (query: string) =>
    renderToStaticMarkup(
      <MemoryRouter initialEntries={["/projects/p" + query]}>
        <Detail
          b={b}
          p={p}
          area={false}
          run={vi.fn()}
          edit={vi.fn()}
          create={vi.fn()}
        />
      </MemoryRouter>,
    );
  expect(show("")).toContain("更多项目操作");
  expect(show("")).toContain("新建行动");
  expect(show("")).not.toContain("确认完成");
  expect(show("?finish=1")).toContain("确认完成");
});

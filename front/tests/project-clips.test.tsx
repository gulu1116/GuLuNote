import "fake-indexeddb/auto";
import { expect, it, vi } from "vitest";
import { MemoryRouter } from "react-router-dom";
import { renderToStaticMarkup } from "react-dom/server";
import { Favorites } from "../src/resources/Views";
import { Files } from "../src/resources/Deliveries";
import { Clippings } from "../src/resources/Clippings";
import { scope, starIndex, type Snapshot, type Controls } from "../src/resources/model";
import { TaskDetail } from "../src/projects/TaskDetail";
import { Detail } from "../src/projects/Detail";
import type { Project, Board } from "../src/projects/model";

vi.mock("../src/data/session", () => ({
  libraryScope: () => "lib.epoch",
  capabilities: () => ({ clips_enabled: true }),
}));

const resources: Snapshot = {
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

function controls(data: Snapshot): Controls {
  return { data, star: starIndex(data.stars), busy: false, save: vi.fn(), refresh: vi.fn() };
}

it("lists each matching outcome once per file in source order, scanning links once", () => {
  let scans = 0;
  const outcome = (id: string, ids: string[]) => ({
    id, title: id, revision: 1, kind: "fixed", delivered: "2026-12-23",
    is_primary: false, version_note: "",
    get asset_ids() {
      scans++;
      return ids;
    },
  });
  const data = {
    ...resources,
    outcomes: [
      outcome("later", ["a", "missing", "a", "b"]),
      outcome("first", ["b", "a"]),
      outcome("deleted", ["missing"]),
    ],
    files: ["b", "free", "a"].map((id) => ({
      id, title: id, revision: 1, references: [], bytes: 3,
      mime: "text/plain", sha256: "check", owner_note_id: "source",
    })),
  };
  const html = renderToStaticMarkup(
    <MemoryRouter><Files data={data} /></MemoryRouter>,
  );
  const links = html.split("<details>").slice(1).map((section) =>
    Array.from(section.matchAll(/href="\/resources\/outcomes\/([^"]+)"/g), (m) => m[1]),
  );
  expect(links).toEqual([["later", "first"], [], ["later", "first"]]);
  expect(scans).toBe(data.outcomes.length);
});

it("intersects project and area filters without following deleted, foreign or nested projects", () => {
  const row = (id: string) => ({ id, title: id, revision: 1 });
  const data = {
    ...resources,
    projects: ["p", "child", "foreign"].map(row),
    notes: ["gone", "via", "direct", "nest", "wrong", "via", "both", "other"].map(row),
    links: [
      ["project", "p", "note", "via"],
      ["area", "a", "note", "direct"],
      ["project", "p", "note", "both"],
      ["area", "a", "note", "both"],
      ["project", "deleted", "note", "gone"],
      ["area", "a", "project", "deleted"],
      ["project", "p", "project", "child"],
      ["project", "child", "note", "nest"],
      ["area", "p", "note", "wrong"],
      ["area", "a", "clip", "wrong"],
      ["project", "a", "project", "foreign"],
      ["project", "foreign", "note", "other"],
      ["area", "a", "project", "p"],
      ["area", "a", "project", "p"],
    ].map(([owner_type, owner_id, kind, target_id]) => ({
      owner_type, owner_id, kind, target_id,
    })),
  } satisfies Snapshot;
  const ids = (project: string, area: string) =>
    data.notes.filter(scope(data, "note", project, area)).map((x) => x.id);
  expect(ids("", "")).toEqual(data.notes.map((x) => x.id));
  expect(ids("", "a")).toEqual(["via", "direct", "via", "both"]);
  expect(ids("p", "a")).toEqual(["via", "via", "both"]);
  expect(ids("deleted", "")).toEqual(["gone"]);
  expect(ids("child", "a")).toEqual([]);
  expect(data.projects.filter(scope(data, "project", "", "a"))).toEqual([
    row("p"), row("child"),
  ]);
});

it("keeps stars of different kinds separate and renders the original group order", () => {
  const entry = { id: "same", title: "项目", revision: 1 };
  const data = {
    ...resources,
    notes: [{ ...entry, title: "原文", is_favorite: true }],
    groups: [{ ...entry, id: "team", title: "小组" }],
    projects: [entry],
    clips: [{ ...resources.clips[0], ...entry, title: "片段" }],
    stars: [
      { kind: "clip", target_id: "same", group_id: "team" },
      { kind: "project", target_id: "same", group_id: null },
      { kind: "project", target_id: "missing", group_id: null },
      { kind: "note", target_id: "same", group_id: "team" },
    ],
  } satisfies Snapshot;
  const c = controls(data);
  vi.stubGlobal("localStorage", { getItem: () => null });
  try {
    const html = renderToStaticMarkup(
      <MemoryRouter>
        <Favorites c={c} />
      </MemoryRouter>,
    );
    expect(html).toMatch(/未分组.*\/projects\/same.*小组.*\/notes\/same.*\/clips\/same/);
    expect(html).not.toContain("missing");
    expect(html.match(/aria-pressed="true"/g)).toHaveLength(2);
  } finally {
    vi.unstubAllGlobals();
  }
});

it("keeps unread and reading links directly accessible before opening clip filters", () => {
  const c = controls(resources);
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

const emptyBoard = {
  projects: [],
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

it("按列表原序显示任务依赖，保留已取消的前置任务，隐藏已取消的子任务", () => {
  const task = {
    id: "main",
    title: "主体",
    status: "Todo",
    description: "",
    note_ids: ["y", "x"],
  };
  const b = {
    ...emptyBoard,
    task,
    enabled: false,
    notes: [
      { id: "x", title: "甲记录" },
      { id: "y", title: "乙记录" },
    ],
    tasks: [
      task,
      { id: "a", title: "甲项", status: "Done" },
      { id: "b", title: "乙项", status: "Todo" },
      { id: "c", title: "丙项", status: "Todo", cancelled_at: "now" },
      { id: "d", title: "丁项", status: "Todo", trashed_at: "now" },
    ],
    relations: [
      { kind: "parent", task_id: "b", target_id: "main" },
      { kind: "parent", task_id: "a", target_id: "main" },
      { kind: "parent", task_id: "d", target_id: "main" },
      { kind: "wait", task_id: "main", target_id: "c" },
      { kind: "wait", task_id: "main", target_id: "a" },
    ],
  } satisfies Board;
  const html = renderToStaticMarkup(
    <MemoryRouter>
      <TaskDetail b={b} run={vi.fn()} />
    </MemoryRouter>,
  );
  expect(html).toMatch(
    /甲记录.*乙记录.*子任务 · 1 \/ 2.*甲项.*乙项.*等待完成 · 1 \/ 2.*甲项.*丙项.*需重新确认/,
  );
  expect(html).toContain("仍要完成？请说明原因");
  expect(html).not.toContain("丁项");
  expect(html).not.toContain('<option value="a"');
  expect(html).toContain('<option value="b"');
});

it("领域可关联来自项目的剪藏，直接关联只列出一次，搜索按全部关联数显示", () => {
  const area = {
    id: "a",
    title: "阅读",
    status: "Doing",
    milestones: [],
    revision: 1,
    description: "",
    next_step: "",
  };
  const project = { ...area, id: "p", title: "书目" };
  const direct = { id: "old-10", title: "摘录" };
  const via = { id: "via-20", title: "摘录" };
  const link = { owner_type: "area", owner_id: "a", role: "member" };
  const b: Board = {
    ...emptyBoard,
    areas: [area],
    projects: [project],
    clips: [via, direct],
    links: [
      { ...link, kind: "project", target_id: "p" },
      { ...link, kind: "clip", target_id: direct.id },
      ...[via.id, direct.id, ..."1234567"].map((target_id) => ({
        owner_type: "project",
        owner_id: "p",
        role: "reference",
        kind: "clip" as const,
        target_id,
      })),
    ],
  };
  const html = renderToStaticMarkup(
    <MemoryRouter initialEntries={["/projects/areas/a?tab=clip"]}>
      <Detail b={b} p={area} area run={vi.fn()} edit={vi.fn()} create={vi.fn()} />
    </MemoryRouter>,
  );
  expect(html).toContain('<option value="via-20">摘录 · via-2</option>');
  expect(html).not.toContain('<option value="old-10"');
  expect(html).toContain("搜索关联内容");
  expect(html).toMatch(/clips\/via-20.*来自 书目.*clips\/old-10.*直接关联 · 来自 书目/);
  expect(html.match(/>解除</g)).toHaveLength(1);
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
  const b = { ...emptyBoard, projects: [p] };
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

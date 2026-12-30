import "fake-indexeddb/auto";
import { afterEach, expect, it, vi } from "vitest";
import { MemoryRouter } from "react-router-dom";
import { renderToStaticMarkup } from "react-dom/server";
import { today } from "../src/data/types";
import { WeekPlanner } from "../src/components/WeekPlanner";
import { Planner } from "../src/pages/Planner";
import { Actions } from "../src/components/Actions";

const model = vi.hoisted(() => ({
  mode: "demo",
  tasks: undefined as object[] | undefined,
  state: null as string | null,
}));
vi.mock("../src/data/session", () => ({
  capabilities: () => ({}),
  libraryScope: () => "planner-test",
}));
vi.mock("../src/data/context", () => ({
  useLibrary: () => ({
    mode: model.mode,
    data: {
      preferences: { timezone: "Asia/Shanghai" },
      tasks: model.tasks ?? [
        {
          id: "1",
          title: "已核对日程",
          description: "",
          date: today("Asia/Shanghai"),
          period: "day",
          due: "",
          noteId: "",
          done: true,
          status: "Done",
        },
      ],
    },
  }),
}));
afterEach(() => vi.unstubAllGlobals());

function render(view: string, compact = false) {
  vi.stubGlobal("localStorage", { getItem: () => model.state });
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={["/planner?view=" + view]}>
      {compact ? <Actions compact /> : <Planner />}
    </MemoryRouter>,
  );
}

it.each([
  ["today", false],
  ["today", true],
  ["all", false],
])("keeps completed tasks actionable in %s (compact=%s)", (view, compact) => {
  model.mode = "demo";
  model.state = null;
  const page = render(view, compact);
  expect(page).toContain('aria-label="撤销完成已核对日程"');
  expect(page).toContain('aria-pressed="true"');
  expect(page).toContain(
    compact ? 'class="task-item done"' : 'class="planner-item done"',
  );
});

it("keeps the planner filter local to the planner, with all states visible at home", () => {
  model.mode = "demo";
  model.state = "Doing,Todo";
  expect(render("today")).not.toContain("已核对日程");
  expect(render("today", true)).toContain("已核对日程");
  expect(render("today", true)).toContain("添加事项");
});

it.each(["month", "future", "schedule"])(
  "opens %s as a single month calendar and keeps the requested filter",
  (view) => {
    model.mode = "api";
    model.state = null;
    const page = render(view);
    expect(page).toContain('aria-label="月历内容"');
    expect(page).toContain('value="' + view + '" selected=""');
    expect(page).toContain("本年");
    expect(page).not.toContain("未来规划");
    expect(page).not.toContain("日程日历");
    expect(page).not.toContain('aria-label="新建事项"');
  },
);

it.each([
  "today",
  "all",
  "week&layout=list",
  "month&layout=list",
  "year&layout=list",
])("exposes a single quick entry with details in %s", (view) => {
  model.mode = "api";
  model.state = null;
  const page = render(view);
  expect(page).toContain('aria-label="新任务标题"');
  expect(page).toContain('aria-label="详细设置"');
  expect(page).not.toContain('aria-label="新建事项"');
  expect(page).not.toContain("待办 · 进行中");
});

it("puts the year goal action in the header without a duplicate entry", () => {
  model.mode = "api";
  model.state = null;
  const page = render("year");
  expect(page).toContain('aria-label="添加年度目标"');
  expect(page).not.toContain('aria-label="新任务标题"');
});

it("places each weekly task once and keeps the original order within the day", () => {
  let reads = 0;
  const tasks = ["先", "后", "截止", "目标"].map((title, i) => ({
    id: String(i),
    title,
    description: "",
    noteId: "",
    done: false,
    get period() {
      reads++;
      return i < 2 ? ("day" as const) : ("week" as const);
    },
    date: i < 2 ? "2026-12-31" : "2026-12-28",
    due: i === 3 ? "" : "2027-01-02",
  }));
  const seen: string[] = [];
  const html = renderToStaticMarkup(
    <WeekPlanner
      tasks={tasks}
      date="2026-12-30"
      now="2026-12-29"
      disabled={false}
      onAdd={vi.fn()}
      onMove={vi.fn()}
      row={(task) => {
        seen.push(task.title);
        return <em key={task.id}>{task.title}</em>;
      }}
    />,
  );
  expect(seen).toEqual(["先", "后", "截止", "目标"]);
  expect(html).toContain("<em>先</em><em>后</em>");
  expect(html).toMatch(/aria-label="2027-01-02"[^]*?<em>截止<\/em>/);
  expect(html).toMatch(/aria-label="本周目标"[^]*?<em>目标<\/em>/);
  expect(reads).toBe(tasks.length);
});

it("keeps local action groups in order, including completed items from the library day", () => {
  model.mode = "demo";
  model.state = null;
  vi.setSystemTime(new Date("2026-12-29T12:00:00Z"));
  const base = {
    title: "事项",
    period: "none",
    due: "",
    date: "",
    description: "",
    done: false,
  };
  const due = { endAt: "2026-12-28" };
  model.tasks = [
    { startAt: "2026-12-29" },
    { endAt: "2026-12-29" },
    due,
    { ...due, done: true, completedAt: "2026-12-28T15:59:00Z" },
    { ...due, done: true, completedAt: "2026-12-28T16:00:00Z" },
    { period: "day", date: "2026-12-29" },
    { startAt: "2026-12-20" },
    { endAt: "2026-12-29T07:30:00+08:00" },
    { ...due, cancelledAt: "2026-12-25" },
  ].map((v, id) => ({ ...base, ...v, id: String(id), title: "事项" + id }));
  const ids = (view: string, compact = false) =>
    Array.from(
      render(view, compact).matchAll(/data-task-id="(\d+)"/g),
      (m) => m[1],
    ).join("");
  try {
    expect(ids("today")).toBe("247105");
    expect(ids("today", true)).toBe("24710");
    expect(ids("missed")).toBe("6");
    model.state = "Doing,Todo";
    expect(ids("today")).toBe("27105");
  } finally {
    model.tasks = undefined;
    model.state = null;
    vi.useRealTimers();
  }
});

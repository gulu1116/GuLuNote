import "fake-indexeddb/auto";
import { afterEach, expect, it, vi } from "vitest";
import { MemoryRouter } from "react-router-dom";
import { renderToStaticMarkup } from "react-dom/server";
import { today } from "../src/data/types";
import { Planner } from "../src/pages/Planner";
import { Actions } from "../src/components/Actions";

const model = vi.hoisted(() => ({
  mode: "demo",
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
      tasks: [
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

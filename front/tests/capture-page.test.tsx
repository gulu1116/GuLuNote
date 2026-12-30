import "fake-indexeddb/auto";
import { asChecklist } from "../src/captures/checklist";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { MemoryRouter } from "react-router-dom";
import { renderToStaticMarkup } from "react-dom/server";
import { calendarLabel, dayQuery } from "../src/captures/calendar";
import { CaptureEntry, CapturePage } from "../src/captures/Timeline";
import { targetsByLine, type Capture, type Target } from "../src/captures/client";
import {
  firstPending,
  keepGroupOrder,
  type Group,
} from "../src/captures/InlineTodos";

const flags = vi.hoisted(() => ({
  capture_enabled: true,
  period_enabled: true,
  inline_todos_enabled: true,
}));
vi.mock("../src/data/session", () => ({
  capabilities: () => flags,
  libraryScope: () => "test.epoch",
}));
vi.mock("../src/data/context", () => ({
  useLibrary: () => ({ data: { preferences: { timezone: "Asia/Shanghai" } } }),
}));
beforeEach(() => {
  vi.stubGlobal("localStorage", { getItem: () => null });
  flags.capture_enabled =
    flags.period_enabled =
    flags.inline_todos_enabled =
      true;
});
afterEach(() => vi.unstubAllGlobals());

function render(url = "/captures") {
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={[url]}>
      <CapturePage />
    </MemoryRouter>,
  );
}

it("opens only everyday controls on the timeline, including in quick windows", () => {
  const page = render();
  expect(page).toContain("今日日记");
  expect(page).toContain("速记内容");
  expect(page).toContain("更多记录操作");
  expect(page).not.toContain("管理全部记录");
  expect(page).not.toContain("周期笔记");
  const quick = render("/captures?quick=1");
  expect(quick).toContain("速记内容");
  expect(quick).not.toContain("速记时间线");
});

it("respects each switch without showing actions from disabled modules", () => {
  flags.inline_todos_enabled = false;
  flags.period_enabled = false;
  const captures = render();
  expect(captures).toContain("速记内容");
  expect(captures).not.toContain("插入待办");
  expect(captures).not.toContain("今日日记");
  flags.capture_enabled = false;
  expect(render()).toContain("前往功能设置");
  flags.period_enabled = true;
  expect(render()).not.toContain("速记内容");
  expect(render()).toContain("打开日记");
});

it("uses exclusive day bounds across a leap day and falls back past the year limit", () => {
  expect(dayQuery("2024-02-29", "2024-03-01")).toEqual({
    days: "1",
    before: "2024-03-01",
    limit: "365",
  });
  expect(dayQuery("2024-01-02", "2024-12-31")).toHaveProperty(
    "before",
    "2024-01-03",
  );
  expect(dayQuery("2024-01-01", "2024-12-31")).toEqual({ manage: "true" });
  expect(calendarLabel("2024-02-29", "2025-01-01")).toBe("2024年2月29日 周四");
});

it("keeps conversion order and disables only lines with a task target", () => {
  const time = "2026-01-04T00:00:00Z";
  const target = (line_id: string | null, target_type: Target["target_type"], id: string) => ({
    target_type, line_id, conversion_id: id, target_id: id, created_at: time,
  });
  const row: Capture = {
    library_epoch: "epoch", library_id: "lib", authorization_version: "1",
    edit_token: "edit", revision: "2", id: "capture", assets: [],
    day_key: "2026-01-04", timezone: "Asia/Shanghai", captured_at: time,
    synced_at: time, processed: true, projection_state: "attached",
    markdown: "- [ ] 甲\r\n- [ ] 乙\r\n- [ ] 丙",
    checkboxes: ["a", "b", null].map((line_id, position) => ({
      position, checked: false, excerpt: "甲乙丙"[position], line_id,
    })),
    targets: [
      target("a", "note", "first"), target("b", "project", "second"),
      target(null, "task", "whole"), target("a", "task", "last"),
    ],
  };
  const byLine = targetsByLine(row);
  expect(byLine("a")).toEqual({ targets: [row.targets[0], row.targets[3]], promoted: true });
  expect(byLine("b")).toEqual({ targets: [row.targets[1]], promoted: false });
  expect(byLine("c")).toEqual({ targets: [], promoted: false });
  const html = renderToStaticMarkup(<MemoryRouter><CaptureEntry row={row} /></MemoryRouter>);
  const inputs = html.match(/<input type="checkbox"[^>]+>/g)!;
  expect(inputs).toHaveLength(3);
  expect(inputs.map((input) => input.includes("disabled"))).toEqual([true, false, false]);
  expect(html.match(/已转任务 · 打开/g)).toHaveLength(2);
});

it("limits compact checklists across documents without truncating the underlying full groups", () => {
  const groups = [
    { pending: 1, items: [{ checked: true }, { checked: false }] },
    {
      pending: 4,
      items: Array.from({ length: 4 }, () => ({ checked: false })),
    },
  ] as Group[];
  const compact = firstPending(groups);
  expect(compact.map((g) => g.items.length)).toEqual([1, 2]);
  expect(compact.flatMap((g) => g.items).some((item) => item.checked)).toBe(
    false,
  );
  expect(groups[1].items).toHaveLength(4);
});

it("keeps just-checked inline rows in place with fresh data until leaving the dashboard", () => {
  const group = (id: string, checked: boolean) =>
    ({
      source_id: id,
      pending: checked ? 0 : 1,
      items: [{ line_id: id, checked }],
    }) as Group;
  const before = firstPending(
    ["a", "b", "c", "d"].map((id) => group(id, false)),
  );
  const after = [
    group("b", false),
    group("c", false),
    group("d", false),
    group("a", true),
  ];
  const ordered = keepGroupOrder(after, before);
  expect(ordered[0]).toBe(after[3]);
  const current = firstPending(ordered, before);
  expect(current.map((g) => g.source_id)).toEqual(["a", "b", "c"]);
  expect(current[0].items[0].checked).toBe(true);
  expect(firstPending(after).map((g) => g.source_id)).toEqual(["b", "c", "d"]);
});


it("adds a task at the caret without splitting a line or duplicating markers", () => {
  expect(asChecklist("", 0, 0)).toEqual({ text: "- [ ] ", start: 6, end: 6 });
  expect(asChecklist("开会\n取件", 4, 4)).toEqual({
    text: "开会\n- [ ] 取件",
    start: 10,
    end: 10,
  });
  expect(asChecklist("- [x] 完成", 2, 2).text).toBe("- [x] 完成");
  expect(asChecklist("\n记录", 0, 0).text).toBe("- [ ] \n记录");
});
it("formats selected lines as tasks and preserves surrounding text and blockquotes", () => {
  const raw = "笔记\n> 验收\n1. 发布\n\n* [x] 已办\n后文";
  const r = asChecklist(raw, 4, raw.indexOf("后文"));
  expect(r.text).toBe("笔记\n> - [ ] 验收\n1. [ ] 发布\n\n* [x] 已办\n后文");
  expect(asChecklist(r.text, r.start, r.end)).toEqual(r);
});

it("preserves pasted Unicode separators in a checklist line", () => {
  const text = "访谈\u2028录音\u2029校对";
  expect(asChecklist(text, 0, text.length).text).toBe("- [ ] " + text);
});

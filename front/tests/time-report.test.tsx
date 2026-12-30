import "fake-indexeddb/auto";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import { expect, it } from "vitest";
import TimeReport, { type TimeData } from "../src/pages/TimeReport";

function report(view: string, data: TimeData, start = "2024-02-25") {
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={["/reports?view=" + view]}>
      <TimeReport
        data={data}
        start={start}
        end="2024-03-10"
        today="2024-03-10"
      />
    </MemoryRouter>,
  );
}

it("groups active minutes from Sunday through leap day by UTC weekday", () => {
  const html = report("activity", {
    activity: {
      minutes: 26,
      previous: 16,
      hours: Array(24).fill(0),
      days: {
        "2024-02-25": 8,
        "2024-02-26": 5,
        "2024-02-29": 3,
        "2024-03-03": 10,
      },
    },
  });
  expect(html).toContain("周一 · 活跃 5 分钟");
  expect(html).toContain("周四 · 活跃 3 分钟");
  expect(html).toContain("周日 · 活跃 18 分钟");
  expect(html).toContain("周二 · 活跃 0 分钟");
  expect(html).toContain("每日活跃分钟：4 天有记录");
  expect(html).toContain("增加 62.5%");
});

it("counts recurring dates independently of their position relative to today", () => {
  const html = report("dates", {
    dates: [-1, 0, 1, 2].map((left, i) => ({
      left,
      repeated: i !== 2,
      title: "纪念" + i,
      id: String(i),
      date: "2024-03-" + String(9 + i).padStart(2, "0"),
    })),
  });
  const values = html.matchAll(/class="kpi-main"><strong>(\d+)</g);
  expect(Array.from(values, (m) => m[1])).toEqual(["1", "2", "1", "3"]);
  expect(html).toContain('class="date-left" data-tone="slate">已过 1 天');
  expect(html).toContain('class="date-left" data-tone="rose">今天');
  expect(html).toContain('class="date-left" data-tone="blue">还有 2 天');
});

it("keeps negative, zero and unrecorded writing days distinct", () => {
  const html = report("words", {
    words: { "2024-02-29": -12, "2024-03-02": 0 },
  });
  expect(html).toContain("每日字数热图：2 天有记录");
  expect(html).toContain("2024-02-29 · 净增 -12 字");
  expect(html).toContain("2024-03-01 · 无记录");
  expect(html).toContain("2024-03-02 · 0 字");
  expect(html).toContain("24年3月");
  expect(report("words", { words: {} })).toContain("本期没有字数变化记录。");
});

it("keeps both habit columns in empty weeks and adds repeated dates in order", () => {
  const habits = {
    done: 4,
    due: 6,
    full_days: 1,
    targets: [],
    days: [
      { day: "2024-02-29", done: 1, due: 2 },
      { day: "2024-03-03", done: 2, due: 2 },
      { day: "2024-02-29", done: 1, due: 2 },
    ],
  };
  const html = report("habits", { habits }, "2024-01-20");
  expect(html).toContain("2024-02-26 至 2024-03-03：打卡 4，应打 6");
  expect(html).toContain("2024-03-04 至 2024-03-10：打卡 0，应打 0");
  expect(html).toContain("66.7%");
  const empty = report("habits", {
    habits: { ...habits, days: [], done: 0, due: 0, full_days: 0 },
  });
  expect(empty).toContain("2024-02-29：打卡 0，应打 0");
  expect(empty).toContain("本期没有打卡记录");
  expect(empty).toContain("<strong>—</strong>");
});

it("uses the earliest peak in both the time heading and the accessible chart", () => {
  const hours = Array(24).fill(0);
  const focus = {
    seconds: 0,
    completed: 0,
    starts: 0,
    stopped: 0,
    active_days: 0,
    hours,
    days: [],
    targets: [],
  };
  const empty = report("focus", { focus });
  expect(empty).toContain("<small>轮次</small>");
  expect(empty).toContain('aria-label="开始时段：暂无记录"');
  hours[9] = hours[20] = 2;
  const peak = report("focus", { focus: { ...focus, starts: 4 } });
  expect(peak).toContain("<small>高峰 9:00–10:00</small>");
  expect(peak).toContain('aria-label="开始时段：最多在 9 时，2 轮"');
  expect(peak).toContain("20:00–21:00 · 2 轮");
});

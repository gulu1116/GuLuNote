import "fake-indexeddb/auto";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import { expect, it } from "vitest";
import TimeReport, { type TimeData } from "../src/pages/TimeReport";

function report(view: string, data: TimeData) {
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={["/reports?view=" + view]}>
      <TimeReport
        data={data}
        start="2024-02-25"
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

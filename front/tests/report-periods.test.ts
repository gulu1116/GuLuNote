import { expect, it } from "vitest";
import { isoWeek, reportBuckets, spanDays } from "../src/lib/report-periods";

it("元旦的 ISO 周可能属于上一年，十二月底也可能是下一年的第一周", () => {
  expect(isoWeek("2021-01-01")).toBe(53);
  expect(isoWeek("2021-01-04")).toBe(1);
  expect(isoWeek("2024-12-30")).toBe(1);
});

it("周统计按周一归组，首尾提示仅含选中的天数", () => {
  const { unit, list } = reportBuckets("2026-12-25", "2027-01-16");
  expect(unit).toBe("week");
  expect(list).toHaveLength(4);
  expect(list[0]).toMatchObject({
    key: "2026-12-21",
    title: "2026-12-25 至 2026-12-27",
    label: "12/25",
  });
  expect(list.at(-1)?.title).toBe("2027-01-11 至 2027-01-16");
});

it("闰日和夏令时切换按日历天计算，时间报表可使用更细的粒度", () => {
  expect(spanDays("2024-02-29", "2024-03-11")).toBe(12);
  const { unit, list } = reportBuckets("2024-02-15", "2024-03-15", 45);
  expect(unit).toBe("day");
  expect(list).toHaveLength(30);
  expect(list[14].title).toBe("2024-02-29");
});

it("跨年区间带年份，长区间的首尾按自然年截断", () => {
  const months = reportBuckets("2025-12-19", "2026-05-01");
  expect(months.list.slice(0, 2).map((x) => x.label)).toEqual([
    "25年12月",
    "26年1月",
  ]);
  const { unit, list } = reportBuckets("2023-03-05", "2026-01-01");
  expect(unit).toBe("year");
  expect(list.map((x) => x.key)).toEqual([
    "2023-01-01",
    "2024-01-01",
    "2025-01-01",
    "2026-01-01",
  ]);
  expect(list[0].title).toBe("2023-03-05 至 2023-12-31");
  expect(list.at(-1)?.title).toBe("2026-01-01 至 2026-01-01");
});

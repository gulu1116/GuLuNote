import { normalizePlanDate, shiftPlanDate } from "./domain";

export const spanDays = (start: string, end: string) =>
  (Date.parse(end) - Date.parse(start)) / 86400000 + 1;

/** 日期来自资料库。周一开周，首尾两个不完整的周期只显示查询范围内的日期。 */
export function reportBuckets(start: string, end: string, dailyLimit = 21) {
  const days = spanDays(start, end);
  const unit =
    days > 730
      ? "year"
      : days > 100
        ? "month"
        : days > dailyLimit
          ? "week"
          : "day";
  const list = [];
  let key = normalizePlanDate(unit, start);
  while (key && key <= end) {
    const next = shiftPlanDate(unit, key, 1);
    const first = key < start ? start : key;
    const last = unit === "day" ? key : shiftPlanDate("day", next, -1);
    const month = Number(key.slice(5, 7));
    list.push({
      key,
      title: unit === "day" ? key : first + " 至 " + (last > end ? end : last),
      label:
        unit === "year"
          ? key.slice(0, 4)
          : unit === "month"
            ? month === 1 || !list.length
              ? `${key.slice(2, 4)}年${month}月`
              : `${month}月`
            : Number(first.slice(5, 7)) + "/" + Number(first.slice(8)),
    });
    key = next;
  }
  return {
    unit,
    list,
    unitName: { year: "年", month: "月", week: "周", day: "日" }[unit],
  };
}

/** ISO 周序号，与计划页的周一至周日一致。 */
export function isoWeek(day: string) {
  const date = new Date(day + "T00:00:00Z");
  date.setUTCDate(date.getUTCDate() - ((date.getUTCDay() + 6) % 7) + 3);
  const first = Date.UTC(date.getUTCFullYear(), 0, 4);
  return (
    1 +
    Math.round(
      ((date.getTime() - first) / 86400000 -
        3 +
        ((new Date(first).getUTCDay() + 6) % 7)) /
        7,
    )
  );
}

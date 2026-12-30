export const planPeriods: readonly string[] = ["day", "week", "month", "year"];
const isoDate = /^\d{4}-\d{2}-\d{2}$/;
export const DAY_MS = 86_400_000;
export const mondayIndex = (date: Date) => (date.getUTCDay() + 6) % 7;
export const utcDay = (d: Date) => d.toISOString().slice(0, 10);
// 只偏移已有的 ISO 日期。表单输入和计划周期仍由 planDate 校验。
export const moveDay = (iso: string, n: number) =>
  utcDay(new Date(Date.parse(iso) + n * DAY_MS));

/** 对齐到计划周期的首日，再按相同单位偏移。库日用 UTC 运算，不随设备夏令时变化。 */
export function planDate(kind: string, value: string, delta?: number) {
  if (!planPeriods.includes(kind) || !isoDate.test(value))
    return "";
  let d = new Date(value + "T12:00:00Z");
  if (Number.isNaN(d.getTime()) || utcDay(d) !== value) return "";
  if (kind === "week") d.setUTCDate(d.getUTCDate() - mondayIndex(d));
  if (kind === "month" || kind === "year") d.setUTCDate(1);
  if (kind === "year") d.setUTCMonth(0);
  if (delta === undefined) return kind === "day" ? value : utcDay(d);

  // 年份 0000 的第一周可能跨入负年份，保持旧客户端对十位截断日期的解析。
  if (d.getUTCFullYear() < 0) d = new Date(utcDay(d) + "T12:00:00Z");
  if (kind === "month") d.setUTCMonth(d.getUTCMonth() + delta);
  else if (kind === "year") d.setUTCFullYear(d.getUTCFullYear() + delta);
  else d.setUTCDate(d.getUTCDate() + (kind === "week" ? 7 : 1) * delta);
  const result = utcDay(d);
  return isoDate.test(result) ? result : "";
}

export function weekDates(date: string) {
  const start = planDate("week", date);
  return Array.from({ length: 7 }, (_, i) => planDate("day", start, i));
}

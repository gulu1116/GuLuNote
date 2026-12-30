export const planPeriods: readonly string[] = ["day", "week", "month", "year"];
const isoDate = /^\d{4}-\d{2}-\d{2}$/;
const dayOf = (d: Date) => d.toISOString().slice(0, 10);

/** 对齐到计划周期的首日，再按相同单位偏移。库日用 UTC 运算，不随设备夏令时变化。 */
export function planDate(kind: string, value: string, delta?: number) {
  if (!planPeriods.includes(kind) || !isoDate.test(value))
    return "";
  let d = new Date(value + "T12:00:00Z");
  if (Number.isNaN(d.getTime()) || dayOf(d) !== value) return "";
  if (kind === "week")
    d.setUTCDate(d.getUTCDate() - ((d.getUTCDay() + 6) % 7));
  if (kind === "month" || kind === "year") d.setUTCDate(1);
  if (kind === "year") d.setUTCMonth(0);
  if (delta === undefined) return kind === "day" ? value : dayOf(d);

  // 年份 0000 的第一周可能跨入负年份，保持旧客户端对十位截断日期的解析。
  if (d.getUTCFullYear() < 0) d = new Date(dayOf(d) + "T12:00:00Z");
  if (kind === "month") d.setUTCMonth(d.getUTCMonth() + delta);
  else if (kind === "year") d.setUTCFullYear(d.getUTCFullYear() + delta);
  else d.setUTCDate(d.getUTCDate() + (kind === "week" ? 7 : 1) * delta);
  const result = dayOf(d);
  return isoDate.test(result) ? result : "";
}

export function weekDates(date: string) {
  const start = planDate("week", date);
  return Array.from({ length: 7 }, (_, i) => planDate("day", start, i));
}

import { shiftPlanDate } from "../lib/domain";

// The timeline endpoint uses an exclusive upper bound and caps recent pages
// at one year. Older days are available only through the all-records view.
export function dayQuery(day: string, today: string) {
  return day < shiftPlanDate("day", today, -364)
    ? { manage: "true" }
    : { days: "1", before: shiftPlanDate("day", day, 1), limit: "365" };
}

export function calendarLabel(day: string, today: string) {
  const date = new Date(day + "T12:00:00Z");
  const year =
    day.slice(0, 4) === today.slice(0, 4) ? "" : date.getUTCFullYear() + "年";
  return (
    year +
    (date.getUTCMonth() + 1) +
    "月" +
    date.getUTCDate() +
    "日 周" +
    "日一二三四五六"[date.getUTCDay()]
  );
}

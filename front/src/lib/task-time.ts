import type { Task } from "../data/types";

const formatters = new Map<string, Intl.DateTimeFormat>();
// 输入和展示都按库区处理，不能让 Date.parse 用浏览器本地时区解释墙上时间。
export function inZone(value: string, zone: string) {
  if (!value || value.length === 10) return value;
  let format = formatters.get(zone);
  if (!format) {
    format = new Intl.DateTimeFormat("sv-SE", {
      timeZone: zone,
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      hourCycle: "h23",
      timeZoneName: "longOffset",
    });
    formatters.set(zone, format);
  }
  const p = Object.fromEntries(
    format.formatToParts(new Date(value)).map((x) => [x.type, x.value]),
  );
  return (
    p.year +
    "-" +
    p.month +
    "-" +
    p.day +
    "T" +
    p.hour +
    ":" +
    p.minute +
    (p.timeZoneName.slice(3).replace("−", "-") || "+00:00")
  );
}

export function offsets(local: string, zone: string) {
  if (!/^\d{4}-\d\d-\d\dT\d\d:\d\d$/.test(local)) return [];
  const stamp = Date.parse(local + "Z");
  if (!Number.isFinite(stamp)) return [];
  const choices = new Set(
    [-1, 0, 1].map((d) =>
      inZone(new Date(stamp + d * 86400000).toISOString(), zone).slice(16),
    ),
  );
  return [...choices]
    .map((offset) => local + offset)
    .filter((iso) => inZone(iso, zone) === iso);
}

export function normalizeTask(t: Task, zone: string) {
  return {
    ...t,
    startAt: inZone(t.startAt || "", zone),
    endAt: inZone(t.endAt ?? t.due, zone),
  };
}
export const endOf = (t: Task) => t.endAt ?? t.due;
export const dayOf = (s?: string) => s?.slice(0, 10) || "";
export const labelTime = (s?: string) =>
  s?.replace("T", " ").replace(/([+-]\d{2}:\d{2})$/, " (UTC$1)") || "";
export function timingError(t: Task, zone: string) {
  const s = t.startAt || "",
    e = endOf(t);
  if (t.taskType === "schedule" && !s && !e) return "日程至少要有开始或结束。";
  for (const v of [s, e])
    if (v.length > 10 && !offsets(v.slice(0, 16), zone).includes(v))
      return "此时间在库时区不存在，请重新选择。";
  if (
    s &&
    e &&
    (dayOf(s) > dayOf(e) ||
      (dayOf(s) === dayOf(e) &&
        s.length > 10 &&
        e.length > 10 &&
        Date.parse(s) > Date.parse(e)))
  )
    return "结束不能早于开始，请调整结束时间。";
  return "";
}
export function localFacts(t: Task, base: string, instant = Date.now()) {
  const end = endOf(t),
    s = dayOf(t.startAt),
    e = dayOf(end),
    a = t.period === "day" ? t.date : "";
  const active = !(t.done || t.cancelledAt || t.trashedAt);
  const expired =
    e && (end.length === 10 ? e < base : Date.parse(end) <= instant);
  const group = !active
    ? null
    : expired
      ? "overdue"
      : e && (e === base || a === base || (s && s <= base && base <= e))
        ? "ending"
        : !e && (s || a) === base
          ? "starting"
          : null;
  return {
    group,
    missed: active && !group && !!(s || a) && (s || a) < base,
    conflict: !!(a && e && a > e),
    unplanned: !s && !e && t.period === "none",
  };
}
export function occupies(t: Task, from: string, to: string) {
  const end = endOf(t),
    s = dayOf(t.startAt),
    e = dayOf(end);
  if (s && e && s !== e)
    return (
      s < to && (e > from || (e === from && end.slice(11, 16) !== "00:00"))
    );
  return !!(s || e) && (s || e) >= from && (s || e) < to;
}

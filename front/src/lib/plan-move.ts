import type { Task } from "../data/types";
import { shiftPlanDate } from "./domain";
import { dayOf, endOf, offsets, timingError } from "./task-time";

export function moveFields(
  task: Task,
  from: string,
  to: string,
  zone: string,
  intent: "arrange" | "shift" | "deadline",
) {
  const delta = (Date.parse(to) - Date.parse(from)) / 86400000;
  if (!Number.isInteger(delta)) throw Error("请选择改期日期。");
  if (intent === "arrange") {
    if (task.startAt) throw Error("此项已有开始，请编辑排期。");
    return { period: "day" as const, date: to };
  }
  function shift(value: string) {
    if (!value) return "";
    const day = shiftPlanDate("day", dayOf(value), delta);
    if (!day) throw Error("日期超出可用范围。");
    if (value.length === 10) return day;
    const choices = offsets(day + value.slice(10, 16), zone);
    if (!choices.length) throw Error("当地没有这个钟点，请在详情中重选。");
    if (choices.length > 1)
      throw Error("当地有两个相同钟点，请在详情中选择偏移。");
    return choices[0];
  }
  const fields = {
    ...(intent === "shift" && task.startAt
      ? { startAt: shift(task.startAt) }
      : {}),
    ...(endOf(task) ? { endAt: shift(endOf(task)) } : {}),
  };
  const error = timingError({ ...task, ...fields }, zone);
  if (error) throw Error(error);
  return fields;
}

import type { Task } from "../data/types";
import { normalizePlanDate } from "../lib/domain";

// “今天”取库日，不能沿用昨天打开页面时留下的 URL 日期。
// null 跟随视图，空字符串是用户显式选择“不安排日期”。
export function taskPlan(
  view: string,
  date: string,
  today: string,
  override: string | null,
): Pick<Task, "period" | "date"> {
  if (override === "") return { period: "none", date: "" };
  if (override || view === "today" || view === "day") {
    return {
      period: "day",
      date: override || (view === "today" ? today : date),
    };
  }
  if (view === "week" || view === "month" || view === "year") {
    return { period: view, date: normalizePlanDate(view, date) };
  }
  return { period: "none", date: "" };
}

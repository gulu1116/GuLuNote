import { today } from "../data/types";
import { shiftPlanDate } from "./domain";

export const conversationPurposes: Record<string, string> = {
  general: "自由提问",
  compare: "比较资料",
  decisions: "梳理决策",
  weekly: "每周回顾",
};
export function conversationGroup(
  value: string,
  timezone: string,
  now = new Date(),
) {
  const date = today(timezone, new Date(value));
  const current = today(timezone, now);
  if (date >= current) return "今天";
  if (date === shiftPlanDate("day", current, -1)) return "昨天";
  if (date >= shiftPlanDate("day", current, -6)) return "近七天";
  if (date.slice(0, 7) === current.slice(0, 7)) return "本月更早";
  return date.slice(0, 7).replace("-", "年") + "月";
}
export function sameConversationProvider(
  binding: { providerId?: string; providerRevision?: string },
  provider?: { id: string; revision: string },
) {
  return (
    !!provider &&
    binding.providerId === provider.id &&
    binding.providerRevision === String(provider.revision)
  );
}

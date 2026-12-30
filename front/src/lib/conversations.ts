import { today } from "../data/types";
import { planDate } from "./plan-date";

export const conversationPurposes: Record<string, string> = {
  general: "自由提问",
  compare: "比较资料",
  decisions: "梳理决策",
  weekly: "每周回顾",
};
export function conversationGrouper(zone: string, current: string) {
  let yesterday: string | undefined, recent: string | undefined;
  const month = current.slice(0, 7);
  return ({ updated_at }: { updated_at: string }) => {
    const date = today(zone, new Date(updated_at));
    if (date >= current) return "今天";
    yesterday ??= planDate("day", current, -1);
    if (date === yesterday) return "昨天";
    recent ??= planDate("day", current, -6);
    if (date >= recent) return "近七天";
    if (date.slice(0, 7) === month) return "本月更早";
    return date.slice(0, 7).replace("-", "年") + "月";
  };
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

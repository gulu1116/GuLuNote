export const toolPages = [
  ["focus", "专注", "focus_enabled"],
  ["habits", "打卡", "habits_enabled"],
  ["dates", "倒数纪念", "occasions_enabled"],
  ["handoff", "提议与交接", "handoff_enabled"],
] as const;
export function availableTools(cap: Record<string, unknown> | undefined) {
  return toolPages.filter(([, , flag]) => cap?.[flag]);
}

// Recovery displays preferences in storage order. The settings form has its own category order.
const fields = {
  captureEnabled: "capture_enabled",
  periodEnabled: "period_enabled",
  inlineTodosEnabled: "inline_todos_enabled",
  projectsEnabled: "projects_enabled",
  templatesEnabled: "templates_enabled",
  clipsEnabled: "clips_enabled",
  viewsEnabled: "views_enabled",
  reportsEnabled: "reports_enabled",
  remindersEnabled: "reminders_enabled",
  focusEnabled: "focus_enabled",
  habitsEnabled: "habits_enabled",
  writingEnabled: "writing_enabled",
  occasionsEnabled: "occasions_enabled",
  handoffEnabled: "handoff_enabled",
  wordHistoryEnabled: "word_history_enabled",
  activityHistoryEnabled: "activity_history_enabled",
  aiEnabled: "ai_enabled",
  automationEnabled: "automation_enabled",
} as const;

type Feature = keyof typeof fields;
export type FeaturePreferences = Partial<Record<Feature, boolean>>;

const labels = [
  ["captureEnabled", "速记", "记录", "随手记录文字和图片"],
  [
    "periodEnabled",
    "日记录",
    "记录",
    "在周历打开日记和周期笔记",
  ],
  [
    "templatesEnabled",
    "模板",
    "记录",
    "用预设内容新建笔记",
  ],
  ["clipsEnabled", "剪藏", "记录", "把网页资料保存到资料库"],
  [
    "writingEnabled",
    "写作草稿与冲刺",
    "记录",
    "暂存选段，设置字数目标",
  ],
  [
    "inlineTodosEnabled",
    "文内待办",
    "行动",
    "汇总笔记里的待办项",
  ],
  [
    "projectsEnabled",
    "项目与领域",
    "行动",
    "关联任务、笔记和资料",
  ],
  ["remindersEnabled", "提醒", "行动", "按计划接收提醒"],
  [
    "focusEnabled",
    "专注计时",
    "行动",
    "为任务、笔记和项目计时",
  ],
  ["habitsEnabled", "习惯打卡", "行动", "按周追踪目标和补签"],
  [
    "occasionsEnabled",
    "倒数与纪念日",
    "行动",
    "在日程中查看重要日期",
  ],
  ["viewsEnabled", "进阶视图", "复盘", "按条件查看资料"],
  [
    "reportsEnabled",
    "报表",
    "复盘",
    "查看行动、笔记与时间统计",
  ],
  [
    "wordHistoryEnabled",
    "记录字数变化",
    "复盘",
    "仅统计开启后的新编辑",
  ],
  [
    "activityHistoryEnabled",
    "记录活跃分钟",
    "复盘",
    "仅统计开启后的活跃时段",
  ],
  [
    "aiEnabled",
    "AI 调用",
    "AI",
    "开启后可发起问答，关闭仍可查历史",
  ],
  [
    "automationEnabled",
    "自动整理",
    "AI",
    "需验证 AI 服务并逐条复核规则",
  ],
  [
    "handoffEnabled",
    "提议与离线交接",
    "AI",
    "从笔记提取行动，导出只读副本",
  ],
] as const satisfies readonly [Feature, string, string, string][];

export const features = labels.map(
  ([key, ...text]) => [key, fields[key], ...text] as const,
);

export function readFeatures(
  settings: Record<string, { value?: boolean; effective?: boolean }>,
): FeaturePreferences {
  return Object.fromEntries(
    Object.entries(fields).map(([key, field]) => [
      key,
      settings[field]?.[field === "ai_enabled" ? "effective" : "value"] ?? false,
    ]),
  );
}

export function featureValues(p: FeaturePreferences) {
  return Object.fromEntries(features.map(([key]) => [key, p[key]]));
}

const settingNames: Record<string, string> = {
  timezone: "知识库时区",
  attachment_max_bytes: "普通附件上限",
  video_extensions: "允许的视频扩展名",
  trash_retention_days: "回收站保留天数",
  version_limit: "保留手动版本数量",
};

function settingValue(key: string, value: unknown) {
  if (typeof value === "boolean") return value ? "开启" : "关闭";
  if (key === "video_extensions" && Array.isArray(value))
    return value.length ? value.join("、") : "不限";
  if (typeof value === "number") {
    if (key === "attachment_max_bytes") return value / 1024 ** 2 + " MiB";
    if (key === "trash_retention_days")
      return value === 0 ? "永不自动清理" : value + " 天";
  }
  return String(value);
}

export function featureSummary(key: string, previous: unknown, next: unknown) {
  const name =
    features.find(([, field]) => field === key)?.[2] ??
    settingNames[key] ??
    key;
  return `${name} · ${settingValue(key, previous)} → ${settingValue(key, next)}`;
}

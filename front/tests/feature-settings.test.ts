import { expect, it } from "vitest";
import { features, featureValues, featureSummary, readFeatures } from "../src/data/features";
import { defaultPreferences } from "../src/data/types";
import { previewText, excerpt } from "../src/lib/domain";

it("every library switch has one storage key and a localized preview", () => {
  expect(new Set(features.map((f) => f[1])).size).toBe(features.length);
  for (const [key, field, label] of features) {
    const restored = featureValues({ ...defaultPreferences, [key]: true });
    expect(restored[key]).toBe(true);
    expect(restored).not.toHaveProperty("timezone");
    expect(featureSummary(field, false, true)).toBe(label + " · 关闭 → 开启");
  }
});

it.each([
  ["attachment_max_bytes", 5242880, 7340032, "普通附件上限 · 5 MiB → 7 MiB"],
  [
    "video_extensions",
    [".webm", ".mp4"],
    [],
    "允许的视频扩展名 · .webm、.mp4 → 不限",
  ],
  ["trash_retention_days", 0, 90, "回收站保留天数 · 永不自动清理 → 90 天"],
  ["version_limit", 20, 12, "保留手动版本数量 · 20 → 12"],
  ["timezone", "UTC", "Europe/Paris", "知识库时区 · UTC → Europe/Paris"],
] as const)("shows the form label and units for %s", (key, from, to, line) => {
  expect(featureSummary(key, from, to)).toBe(line);
});

it("does not expose internal anchors in search or list previews", () => {
  const body =
    "## [快速捕捉](#day-b85f)\n[速记](#capture-0011)\n[汇总结束](#end-abcd-123";
  expect(previewText(body)).toBe("## 快速捕捉\n速记\n汇总结束");
  expect(excerpt(body)).toBe("汇总结束");
  expect(previewText("[示例](#user-chapter)")).toBe("[示例](#user-chapter)");
});

it("reads every stored switch in recovery order and uses the effective AI grant", () => {
  const order = [
    "captureEnabled",
    "periodEnabled",
    "inlineTodosEnabled",
    "projectsEnabled",
    "templatesEnabled",
    "clipsEnabled",
    "viewsEnabled",
    "reportsEnabled",
    "remindersEnabled",
    "focusEnabled",
    "habitsEnabled",
    "writingEnabled",
    "occasionsEnabled",
    "handoffEnabled",
    "wordHistoryEnabled",
    "activityHistoryEnabled",
    "aiEnabled",
    "automationEnabled",
  ];
  expect(Object.keys(readFeatures({}))).toEqual(order);
  expect(Object.values(readFeatures({})).every((flag) => flag === false)).toBe(true);
  for (const [key, field] of features) {
    const p = readFeatures({ [field]: { value: true, effective: false } });
    expect(p[key]).toBe(field !== "ai_enabled");
    expect(Object.values(p).filter(Boolean)).toHaveLength(field === "ai_enabled" ? 0 : 1);
  }
  expect(readFeatures({ ai_enabled: { value: false, effective: true } }).aiEnabled).toBe(true);
});

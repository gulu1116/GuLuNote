import { expect, it } from "vitest";
import { features, featureValues, featureSummary } from "../src/data/features";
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

it("does not expose internal anchors in search or list previews", () => {
  const body =
    "## [快速捕捉](#day-b85f)\n[速记](#capture-0011)\n[汇总结束](#end-abcd-123";
  expect(previewText(body)).toBe("## 快速捕捉\n速记\n汇总结束");
  expect(excerpt(body)).toBe("汇总结束");
  expect(previewText("[示例](#user-chapter)")).toBe("[示例](#user-chapter)");
});

import { expect, it } from "vitest";
import { propertyKey, propertyError } from "../src/components/PropertiesPanel";
import { codePointLength } from "../src/lib/unicode";

it("counts code points at every UTF-16 selection boundary, including unpaired surrogates", () => {
  const sample = "甲😀e\u0301\r\n🇨🇳中\u200d\ud800𠀀\udc00尾";
  for (let start = 0; start <= sample.length; start++)
    for (let end = start; end <= sample.length; end++) {
      const text = sample.slice(start, end);
      expect(codePointLength(text)).toBe(Array.from(text).length);
    }
  const full = "𠀀".repeat(20_000);
  expect(codePointLength(full)).toBe(20_000);
  expect(codePointLength(full + "。")).toBe(20_001);
  expect(propertyError("remark", "𠀀".repeat(4096))).toBe("");
  expect(propertyError("remark", "𠀀".repeat(4097))).toContain("备注");
});

it("keeps composition and multiline input separate from property navigation", () => {
  for (const key of ["Enter", "Escape", "ArrowUp", "ArrowDown"])
    expect(propertyKey(key, true)).toBeUndefined();
  expect(propertyKey("Enter", false, true)).toBeUndefined();
  expect(propertyKey("Enter", false)).toBe("save");
  expect(propertyKey("Escape", false)).toBe("discard");
  expect(propertyKey("ArrowUp", false)).toBe(-1);
  expect(propertyKey("ArrowDown", false)).toBe(1);
  expect(propertyError("remark", "")).toBe("");
  expect(propertyError("next_step", "😀".repeat(512))).toBe("");
  expect(propertyError("next_step", "字".repeat(513))).toContain("下一步");
});

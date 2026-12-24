import { expect, it } from "vitest";
import { propertyKey, propertyError } from "../src/components/PropertiesPanel";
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

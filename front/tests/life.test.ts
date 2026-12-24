import { it, expect } from "vitest";
import { balance } from "../src/lib/life";
it("闰日周年按二月末，超过年限不出现负值", () => {
  const p = { birth: "2000-02-29", years: 25, sleep: 8 };
  expect(balance(p, "2025-02-27")).toMatchObject({
    left: 1,
    age: 24,
    awake: 16,
  });
  expect(balance(p, "2025-02-28")).toMatchObject({
    left: 0,
    age: 25,
    calendar: 1,
    felt: 1,
  });
  expect(balance(p, "2026-01-01")).toMatchObject({
    over: true,
    left: 0,
    awake: 0,
  });
});

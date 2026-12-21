import "fake-indexeddb/auto";
import { expect, it } from "vitest";
import { reportRanges } from "../src/pages/Reports";

it("uses library dates for inclusive rolling ranges and calendar periods", () => {
  const options = reportRanges("2024-03-01");
  const find = (key: string) => options.find((option) => option.key === key);
  expect(find("last")).toMatchObject({
    start: "2024-02-01",
    end: "2024-02-29",
  });
  expect(find("7")?.start).toBe("2024-02-24");
  expect(find("week")?.start).toBe("2024-02-26");
  expect(find("month")?.start).toBe("2024-03-01");
  expect(find("year")?.start).toBe("2024-01-01");
  expect(
    reportRanges("2026-01-01").find((option) => option.key === "last"),
  ).toMatchObject({ start: "2025-12-01", end: "2025-12-31" });
});

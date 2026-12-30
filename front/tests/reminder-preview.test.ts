import "fake-indexeddb/auto";
import { expect, it, vi } from "vitest";
import type { ReminderRule } from "../src/data/types";
import { previewReminders } from "../src/components/Reminders";

const flags = vi.hoisted(() => ({ reminders_enabled: true }));
vi.mock("../src/data/session", () => ({ capabilities: () => flags }));

const preview = (reminders: ReminderRule[]) =>
  previewReminders(
    { startAt: "2026-03-08", endAt: "2026-11-01", reminders },
    "America/New_York",
  );

it("keeps the first error while showing later clocks and the earlier fall offset", () => {
  const missing: ReminderRule = { anchor: "start", clock: "02:30", minutes: 0 };
  const invalid: ReminderRule = { anchor: "end", clock: "04:00", minutes: -525601 };
  const repeat: ReminderRule = { anchor: "end", clock: "01:30", minutes: -60 };
  const result = preview([missing, invalid, repeat]);
  expect(result?.error).toBe("请补全提醒时间，或移除这条提醒。");
  expect(result?.moments).toEqual([undefined, undefined, "2026-11-01T04:30:00.000Z"]);
  expect(preview([invalid, missing])?.error).toBe("请输入 0 到 525600 之间的整数分钟。");
});

it("keeps fixed offsets literal and ignores unavailable reminders", () => {
  const rule: ReminderRule = { anchor: "fixed", minutes: 0, at: "2026-11-01T01:30-05:00" };
  expect(preview([rule])).toMatchObject({ error: "", moments: [rule.at] });
  flags.reminders_enabled = false;
  try {
    expect(preview([{ anchor: "fixed", minutes: 0 }])).toBeUndefined();
  } finally {
    flags.reminders_enabled = true;
  }
});

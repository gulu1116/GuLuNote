import { describe, expect, it } from "vitest";
import {
  localFacts,
  labelTime,
  occupies,
  offsets,
  inZone,
  timingError,
} from "../src/lib/task-time";
import { moveFields } from "../src/lib/plan-move";
import { dueToday } from "../src/data/tasks";
import type { Task } from "../src/data/types";
const t = (fields: Partial<Task>): Task => ({
  id: "a",
  title: "t",
  description: "",
  noteId: "",
  done: false,
  date: "",
  due: "",
  period: "none",
  ...fields,
});
const zone = "Asia/Shanghai";
describe("库日排期", () => {
  it.each(["", "2026-12-15", "2026-12-16T23:59+08:00", "2026-12-17"])(
    "今天截止仅在开始日更晚时清空开始，保留原安排 %s",
    (startAt) => {
      const task = t({ startAt, period: "day", date: "2026-12-28" });
      const command = dueToday(task, "2026-12-16");
      expect(command.task).toBe(task);
      expect(command).toStrictEqual({
        type: "task.patch",
        task,
        fields: startAt === "2026-12-17"
          ? { endAt: "2026-12-16", startAt: "" }
          : { endAt: "2026-12-16" },
      });
      expect(task.startAt).toBe(startAt);
    },
  );
  it("改期确认区分夏令时切换时的两个本地时间，全天日期不附加时区", () => {
    expect(labelTime("2026-11-01T01:30-04:00")).toBe(
      "2026-11-01 01:30 (UTC-04:00)",
    );
    expect(labelTime("2026-11-01T01:30-05:00")).toBe(
      "2026-11-01 01:30 (UTC-05:00)",
    );
    expect(labelTime("2026-12-25T09:00+08:00")).toBe(
      "2026-12-25 09:00 (UTC+08:00)",
    );
    expect(labelTime("2026-12-25")).toBe("2026-12-25");
    expect(labelTime()).toBe("");
  });
  it("六个旧样本和同日新范围分开", () => {
    const yesterday = "2026-12-15",
      today = "2026-12-16",
      tomorrow = "2026-12-17";
    const old = (date: string, due: string) => t({ date, due, period: "day" });
    const facts = [
      old(yesterday, tomorrow),
      t({ due: yesterday }),
      old(today, ""),
      t({ period: "week", date: "2026-12-14" }),
      old(tomorrow, today),
      t({}),
      t({ startAt: yesterday, endAt: tomorrow }),
    ].map((item) =>
      localFacts(item, today, Date.parse(today + "T10:00+08:00")),
    );
    expect(facts.map((f) => f.group)).toEqual([
      null,
      "overdue",
      "starting",
      null,
      "ending",
      null,
      "ending",
    ]);
    expect(facts[0].missed).toBe(true);
    expect(facts[4].conflict).toBe(true);
    expect(facts[5].unplanned).toBe(true);
  });
  it("分钟与日期截止、午夜占用与跨区展示", () => {
    const d = "2026-12-16",
      instant = Date.parse(d + "T10:00+08:00");
    expect(localFacts(t({ endAt: d }), d, instant).group).toBe("ending");
    expect(localFacts(t({ endAt: d + "T10:00+08:00" }), d, instant).group).toBe(
      "overdue",
    );
    expect(
      occupies(
        t({ startAt: "2026-12-15", endAt: d + "T00:00+08:00" }),
        d,
        "2026-12-17",
      ),
    ).toBe(false);
    expect(inZone(d + "T18:00+00:00", zone)).toBe("2026-12-17T02:00+08:00");
    expect(
      timingError(t({ startAt: d, endAt: "2026-12-15" }), zone),
    ).toBeTruthy();
  });
  it("旧独立日只移安排，双端平移保留分钟和当地偏移", () => {
    const zone = "America/New_York";
    const item = t({ startAt: "2026-03-07T14:30-05:00", endAt: "2026-03-09" });
    expect(moveFields(item, "2026-03-07", "2026-03-08", zone, "shift")).toEqual(
      { startAt: "2026-03-08T14:30-04:00", endAt: "2026-03-10" },
    );
    expect(
      moveFields(
        t({ period: "day", date: "2026-12-16", due: "2026-12-18" }),
        "2026-12-16",
        "2026-12-23",
        zone,
        "arrange",
      ),
    ).toEqual({ period: "day", date: "2026-12-23" });
    expect(offsets("2026-03-08T02:30", zone)).toHaveLength(0);
    expect(offsets("2026-11-01T01:30", zone)).toHaveLength(2);
    expect(() =>
      moveFields(
        t({ startAt: "2026-03-07T02:30-05:00" }),
        "2026-03-07",
        "2026-03-08",
        zone,
        "shift",
      ),
    ).toThrow();
  });
});

import { afterEach, it, expect, vi } from "vitest";
import { balance, loadLife, saveLife } from "../src/lib/life";

afterEach(() => vi.unstubAllGlobals());

const profile = { birth: "2000-02-29", years: 90, sleep: 7.5, retire: 65 };
function storage() {
  const entries: Record<string, string> = {};
  vi.stubGlobal(
    "localStorage",
    Object.assign(entries, {
      getItem: (key: string) => entries[key] ?? null,
      setItem: (key: string, value: string) => {
        entries[key] = value;
      },
      removeItem: (key: string) => {
        delete entries[key];
      },
    }),
  );
}

it("人生设置跟随本机资料库，跨代次保留，清空时不影响其他库", () => {
  storage();
  saveLife("a", profile);
  expect(loadLife("a", "a.1")).toEqual(profile);
  expect(loadLife("a", "a.2")).toEqual(profile);
  expect(loadLife("ab", "ab.1")).toBeUndefined();
  saveLife("ab", profile);
  saveLife("a");
  expect(loadLife("a", "a.2")).toBeUndefined();
  expect(loadLife("ab", "ab.1")).toEqual(profile);
});

it("旧设置只在同库中回读，冲突时优先当前代次，保存或清空不会复活旧值", () => {
  storage();
  localStorage.setItem("life.a.1", JSON.stringify(profile));
  expect(loadLife("a", "a.2")).toEqual(profile);
  localStorage.setItem("life.a.2", JSON.stringify({ ...profile, sleep: 0 }));
  expect(loadLife("a", "a.2")?.sleep).toBe(0);
  expect(loadLife("a", "a.3")).toBeUndefined();
  saveLife("a", { ...profile, years: 75 });
  expect(loadLife("a", "a.3")?.years).toBe(75);
  expect(localStorage.getItem("life.a.1")).toBeNull();
  localStorage.setItem("life.a.4", JSON.stringify(profile));
  saveLife("a");
  expect(loadLife("a", "a.4")).toBeUndefined();
});

it("损坏、不可访问或不可写的存储不会误报设置已保存", () => {
  storage();
  for (const invalid of [
    "{",
    JSON.stringify({ ...profile, birth: "invalid" }),
    JSON.stringify({ ...profile, sleep: 24 }),
  ]) {
    localStorage.setItem("life.a", invalid);
    expect(loadLife("a", "a.1")).toBeUndefined();
  }
  vi.stubGlobal("localStorage", undefined);
  expect(loadLife("a", "a.1")).toBeUndefined();
  expect(() => saveLife("a", profile)).toThrow();
});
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

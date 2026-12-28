export type Life = {
  birth: string;
  years: number;
  sleep: number;
  retire?: number;
};

// 个人显示偏好跟随本机资料库，不随恢复备份时的编辑代次变化。
function previousKeys(library: string) {
  return Object.keys(localStorage).filter((key) =>
    key.startsWith(`life.${library}.`),
  );
}

export function loadLife(library: string, scope: string): Life | undefined {
  try {
    let raw =
      localStorage.getItem(`life.${library}`) ??
      localStorage.getItem(`life.${scope}`);
    if (!raw) {
      // 旧版仅在该库有唯一一份历史设置时才可安全还原。
      const keys = previousKeys(library);
      if (keys.length === 1) raw = localStorage.getItem(keys[0]);
    }
    if (!raw) return;
    const p = JSON.parse(raw);
    if (
      typeof p?.birth === "string" &&
      Number.isFinite(Date.parse(p.birth)) &&
      Number.isInteger(p.years) &&
      p.years > 0 &&
      p.years <= 999 &&
      Number.isFinite(p.sleep) &&
      p.sleep >= 0 &&
      p.sleep < 24 &&
      (p.retire == null ||
        (Number.isInteger(p.retire) && p.retire > 0 && p.retire <= 999))
    )
      return p;
  } catch {
    // 禁用站点存储或损坏的记录不应阻止其余时间报表打开。
    return;
  }
}

export function saveLife(library: string, profile?: Life) {
  const key = `life.${library}`;
  if (profile) localStorage.setItem(key, JSON.stringify(profile));
  for (const old of previousKeys(library)) localStorage.removeItem(old);
  if (!profile) localStorage.removeItem(key);
}

const day = 86400000;
function anniversary(birth: string, years: number) {
  const date = new Date(birth);
  const month = date.getUTCMonth();
  date.setUTCFullYear(date.getUTCFullYear() + years);
  if (date.getUTCMonth() !== month) date.setUTCDate(0);
  return date.getTime();
}
export function balance(profile: Life, today: string) {
  const { birth, years, sleep, retire } = profile;
  const first = Date.parse(birth),
    current = Date.parse(today);
  const target = anniversary(birth, years);
  const left = Math.max(0, (target - current) / day);
  const calendar = Math.min(
    1,
    Math.max(0, (current - first) / (target - first)),
  );
  const felt = Math.log1p(calendar * years) / Math.log1p(years);
  const elapsed = Number(today.slice(0, 4)) - Number(birth.slice(0, 4));
  return {
    calendar,
    felt,
    left,
    age: elapsed - Number(anniversary(birth, elapsed) > current),
    awake: Math.floor(left * (24 - sleep)),
    over: target < current,
    retired: retire
      ? Math.max(0, (anniversary(birth, retire) - current) / day)
      : undefined,
  };
}

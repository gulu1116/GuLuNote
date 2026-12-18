export type Life = {
  birth: string;
  years: number;
  sleep: number;
  retire?: number;
};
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

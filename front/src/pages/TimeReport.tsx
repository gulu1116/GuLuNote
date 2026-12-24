import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { libraryScope } from "../data/server";
import { balance, type Life } from "../lib/life";
import { Modal } from "../components/Primitives";

export type TimeData = {
  focus?: {
    seconds: number;
    completed: number;
    stopped: number;
    starts: number;
    active_days: number;
    hours: number[];
    days: { day: string; seconds: number }[];
    targets: { title: string; seconds: number }[];
  };
  habits?: {
    done: number;
    due: number;
    full_days: number;
    days: { day: string; done: number; due: number }[];
    targets: {
      id: string;
      title: string;
      done: number;
      due: number;
      current: number;
      longest: number;
      last_day: string | null;
      start_day: string;
    }[];
  };
  dates?: {
    id: string;
    title: string;
    date: string;
    left: number;
    repeated: boolean;
    task?: string;
  }[];
  words?: Record<string, number>;
  activity?: {
    minutes: number;
    previous: number;
    hours: number[];
    days: Record<string, number>;
  };
  history?: Record<string, string>;
};
const pct = (n: number, d = 1) =>
  d ? ((100 * n) / d).toFixed(1).replace(/\.0$/, "") + "%" : "—";
const duration = (seconds: number) =>
  seconds < 60 ? seconds + " 秒" : Math.floor(seconds / 60) + " 分钟";
function Totals({ items }: { items: Record<string, number | string> }) {
  return (
    <dl className="time-kpis">
      {Object.entries(items).map(([label, value]) => (
        <div key={label}>
          <dt>{label}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}
function Bars({ name, rows }: { name: string; rows: [string, number][] }) {
  const peak = Math.max(1, ...rows.map(([, n]) => Math.abs(n)));
  return (
    <section className="time-bars">
      <h3>{name}</h3>
      {!rows.some(([, n]) => n !== 0) ? (
        <p>本期暂无变化</p>
      ) : (
        <div tabIndex={0} aria-label={name}>
          {rows.map(([key, n]) => (
            <span key={key} title={key + " · " + n}>
              {n || ""}
              <i
                style={{
                  height: (Math.abs(n) / peak) * 76 + 2,
                  opacity: !n ? 0.12 : 1,
                  background: n < 0 ? "#c47144" : undefined,
                }}
              />
              <small>{key.length === 10 ? key.slice(5) : key}</small>
            </span>
          ))}
        </div>
      )}
    </section>
  );
}
function grouped(
  entries: [string, number][],
  monthly: boolean,
): [string, number][] {
  if (!monthly) return entries;
  const groups: Record<string, number> = {};
  for (const [date, n] of entries) {
    const key = date.slice(0, 7);
    groups[key] = (groups[key] || 0) + n;
  }
  return Object.entries(groups);
}
function lifeKey() {
  return "life." + libraryScope();
}
function loadLife(): Life | undefined {
  try {
    const p = JSON.parse(localStorage.getItem(lifeKey()) || "null");
    if (p?.birth && p.years > 0 && p.sleep >= 0 && p.sleep < 24) return p;
  } catch {
    return;
  }
}
function LifeReport({
  profile,
  today,
  curve,
}: {
  profile: Life;
  today: string;
  curve: boolean;
}) {
  const b = balance(profile, today);
  const date = new Date(today);
  const month = date.getUTCMonth(),
    year = date.getUTCFullYear();
  const until = (month: number) =>
    Math.round((Date.UTC(year, month, 1) - date.getTime()) / 86400000) - 1;
  if (!curve)
    return (
      <>
        <Totals
          items={{
            年龄: b.age + " 岁",
            目标年限: profile.years + " 年",
            剩余: b.over ? "已超过目标" : b.left + " 天",
            清醒时间: b.awake.toLocaleString() + " 小时",
            ...(b.retired === undefined ? {} : { 距退休: b.retired + " 天" }),
          }}
        />
        <p>
          按库日期 {today} 计算，今日之后本周还剩{" "}
          {6 - ((date.getUTCDay() + 6) % 7)} 天，本月 {until(month + 1)}{" "}
          天，今年 {until(12)} 天。可支配时间按剩余天数 × 每日清醒{" "}
          {24 - profile.sleep} 小时估算。
        </p>
      </>
    );
  return (
    <>
      <Totals
        items={{
          日历进度: pct(b.calendar),
          感知进度: pct(b.felt),
          差值: ((b.felt - b.calendar) * 100).toFixed(1) + " 个百分点",
        }}
      />
      <svg
        className="life-curve"
        viewBox="0 0 400 125"
        role="img"
        aria-label="日历进度直线和感知进度示意曲线"
      >
        <path d="M8 116L392 8" stroke="currentColor" strokeDasharray="4 3" />
        <polyline
          points={Array.from({ length: 101 }, (_, i) =>
            [
              8 + i * 3.84,
              116 -
                (108 * Math.log1p((i * profile.years) / 100)) /
                  Math.log1p(profile.years),
            ].join(","),
          ).join(" ")}
          stroke="var(--accent)"
          strokeWidth={2.5}
          fill="none"
        />
        <circle
          cx={8 + b.calendar * 384}
          cy={116 - 108 * b.felt}
          r={4}
          fill="var(--accent)"
        />
      </svg>
      <p>
        虚线为日历进度。感知曲线按 ln(1 + 日历进度 × 目标年限) ÷ ln(1 +
        目标年限) 绘制，仅供示意。
      </p>
    </>
  );
}
export default function TimeReport({
  data,
  today,
  start,
  end,
}: {
  data: TimeData;
  today: string;
  start: string;
  end: string;
}) {
  const [params, set] = useSearchParams();
  const [profile, save] = useState(loadLife);
  const [editing, open] = useState(false);
  const [error, fail] = useState("");
  const { focus: f, habits: h, dates, words, activity: a } = data;
  const links: Record<string, string> = {};
  if (f) links.focus = "专注";
  if (h) links.habits = "打卡";
  if (dates) links.dates = "倒数纪念";
  if (words) links.words = "字数";
  if (a) links.activity = "活跃时段";
  if (profile) {
    links.balance = "人生余额";
    links.curve = "人生曲线";
  }
  const requested = params.get("view") || "";
  const view = Object.hasOwn(links, requested)
    ? requested
    : Object.keys(links)[0];
  const monthly = Date.parse(end) - Date.parse(start) > 90 * 86400000;
  function select(key: string) {
    const next = new URLSearchParams(params);
    next.set("view", key);
    set(next, { replace: true });
  }
  function store(next?: Life) {
    try {
      if (next) localStorage.setItem(lifeKey(), JSON.stringify(next));
      else localStorage.removeItem(lifeKey());
      save(next);
      open(false);
      select(next ? "balance" : "focus");
    } catch {
      fail("无法保存，请允许本机存储。");
    }
  }
  const checkpoint =
    data.history?.[
      view === "words" ? "word_history_enabled" : "activity_history_enabled"
    ];
  return (
    <section className="time-report">
      <div className="time-options">
        {Object.entries(links).map(([key, name]) => (
          <button
            key={key}
            className="text-button"
            aria-pressed={key === view}
            onClick={() => select(key)}
          >
            {name}
          </button>
        ))}
        <button className="text-button" onClick={() => open(true)}>
          人生设置
        </button>
      </div>
      {view === "focus" && f && (
        <>
          <Totals
            items={{
              有效时长: duration(f.seconds),
              正常完成: f.completed,
              中途终止: f.stopped,
              完成率: pct(f.completed, f.starts),
              活跃天数: f.active_days,
            }}
          />
          <Link to="/tools/focus">打开专注计时 →</Link>
          <Bars
            name="专注趋势 · 分钟"
            rows={grouped(
              f.days.map((d) => [d.day, d.seconds]),
              monthly,
            ).map(([k, n]) => [k, Number((n / 60).toFixed(1))])}
          />
          <Bars
            name="开始时段 · 轮次"
            rows={f.hours.map((n, i) => [i + "时", n])}
          />
          {f.targets.map((r, i) => (
            <div className="time-line" key={i}>
              <strong>{r.title}</strong>
              <span>{duration(r.seconds)}</span>
            </div>
          ))}
        </>
      )}
      {view === "habits" && h && (
        <>
          <Totals
            items={{
              打卡: h.done,
              应打: h.due,
              完成率: pct(h.done, h.due),
              全勤天数: h.full_days,
            }}
          />
          <Link to="/tools/habits">打开打卡周历 →</Link>
          <Bars
            name="打卡次数"
            rows={grouped(
              h.days.map((d) => [d.day, d.done]),
              monthly,
            )}
          />
          {h.targets.map((t) => (
            <div key={t.id} className="time-line">
              <strong>{t.title}</strong>
              <span>
                {t.start_day > end
                  ? "尚未开始"
                  : t.done +
                    "/" +
                    t.due +
                    " · 连续 " +
                    t.current +
                    " 天 · 最长 " +
                    t.longest +
                    " 天"}
              </span>
              <small>
                {t.due > t.done ? "漏打 " + (t.due - t.done) + " 次 · " : ""}
                {t.last_day ? "上次 " + t.last_day : "暂无打卡"}
              </small>
            </div>
          ))}
        </>
      )}
      {view === "dates" && dates && (
        <>
          <Totals
            items={{
              今天: dates.filter((d) => !d.left).length,
              将到: dates.filter((d) => d.left > 0).length,
              已过: dates.filter((d) => d.left < 0).length,
              每年重复: dates.filter((d) => d.repeated).length,
            }}
          />
          <p>按库日期 {today} 排列，不受上方区间限制。</p>
          <Link to="/tools/dates">管理纪念日 →</Link>
          {dates.map((d) => (
            <div key={d.id} className="time-line">
              <Link to={"/tools/dates?item=" + d.id}>{d.title}</Link>
              <span>
                {d.date} ·{" "}
                {d.left
                  ? (d.left > 0 ? "还有 " : "已过 ") + Math.abs(d.left) + " 天"
                  : "今天"}
              </span>
              {d.task && <Link to={"/planner?task=" + d.task}>关联日程</Link>}
            </div>
          ))}
        </>
      )}
      {view === "words" && words && (
        <>
          <Totals
            items={{
              净增字数: Object.values(words).reduce((x, y) => x + y, 0),
              写作天数: Object.keys(words).length,
              本期首次记录: Object.keys(words)[0] || "—",
            }}
          />
          <Bars name="每月净增" rows={grouped(Object.entries(words), true)} />
          <div className="word-heat" aria-label="每日字数热图">
            {Array.from(
              { length: (Date.parse(end) - Date.parse(start)) / 86400000 + 1 },
              (_, i) => {
                const d = new Date(Date.parse(start) + i * 86400000)
                    .toISOString()
                    .slice(0, 10),
                  n = words[d];
                return (
                  <span
                    key={d}
                    title={d + " · " + (n ?? "无记录")}
                    style={
                      n === undefined
                        ? {}
                        : {
                            background: n < 0 ? "#c47144" : "var(--accent)",
                            opacity: Math.min(
                              1,
                              0.33 + Math.log1p(Math.abs(n)) / 10,
                            ),
                          }
                    }
                  />
                );
              },
            )}
          </div>
          <p>颜色越深变化越大，橙色表示净减少。</p>
        </>
      )}
      {view === "activity" && a && (
        <>
          <Totals
            items={{
              活跃分钟: a.minutes,
              活跃天数: Object.keys(a.days).length,
              上一等长区间: a.previous + " 分钟",
              变化: a.minutes - a.previous + " 分钟",
            }}
          />
          <Bars
            name="每小时活跃分钟"
            rows={a.hours.map((n, i) => [i + "时", n])}
          />
          <Bars
            name="星期分布"
            rows={[..."一二三四五六日"].map((s, i) => [
              "周" + s,
              Object.entries(a.days).reduce(
                (n, [day, v]) =>
                  n + ((new Date(day).getUTCDay() + 6) % 7 === i ? v : 0),
                0,
              ),
            ])}
          />
        </>
      )}
      {profile && (view === "balance" || view === "curve") && (
        <LifeReport profile={profile} today={today} curve={view === "curve"} />
      )}
      {checkpoint && ["words", "activity"].includes(view) && (
        <p>最近于 {checkpoint} 启用记录。未启用期间的数据不会补记。</p>
      )}
      {(!words || !a || !view) && (
        <p>
          字数和活跃时段可在 <Link to="/settings/features">功能管理</Link>{" "}
          单独开启。
        </p>
      )}
      {editing && (
        <Modal title="人生设置" onClose={() => open(false)}>
          <p>仅保存在本机浏览器，清空后隐藏人生余额和曲线。</p>
          <form
            className="life-form"
            onSubmit={(e) => {
              e.preventDefault();
              const values = new FormData(e.currentTarget);
              store({
                birth: String(values.get("birth")),
                years: Number(values.get("years")),
                sleep: Number(values.get("sleep")),
                retire: Number(values.get("retire")) || undefined,
              });
            }}
          >
            <label>
              出生日期
              <input
                required
                name="birth"
                type="date"
                min="1000-01-01"
                max={today}
                defaultValue={profile?.birth}
              />
            </label>
            <label>
              目标年限
              <input
                required
                name="years"
                type="number"
                min="1"
                max="999"
                defaultValue={profile?.years ?? 90}
              />
            </label>
            <label>
              每日睡眠（小时）
              <input
                required
                name="sleep"
                type="number"
                min="0"
                max="23.99"
                step=".01"
                defaultValue={profile?.sleep ?? 8}
              />
            </label>
            <label>
              退休年龄（选填）
              <input
                name="retire"
                type="number"
                min="1"
                max="999"
                defaultValue={profile?.retire}
              />
            </label>
            {error && <p role="alert">{error}</p>}
            <div className="action-row">
              <button className="primary">保存到本机</button>
              {profile && (
                <button
                  type="button"
                  className="text-button"
                  onClick={() => store()}
                >
                  清空个人设置
                </button>
              )}
            </div>
          </form>
        </Modal>
      )}
    </section>
  );
}

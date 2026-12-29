import { useEffect, useState, type CSSProperties, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { getLibraryId, libraryScope } from "../data/session";
import { balance, loadLife, saveLife, type Life } from "../lib/life";
import { normalizePlanDate } from "../lib/domain";
import { reportBuckets, spanDays } from "../lib/report-periods";
import { Icon, Modal, type Tone } from "../components/Primitives";
import {
  BarChart,
  CalendarHeat,
  HBars,
  HeatLegend,
  HourStrip,
  Insight,
  Kpi,
  Legend,
  Meter,
  formatNumber,
  type Bin,
} from "../components/Charts";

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
/** 秒数按量级显示：不足一分钟显示秒，一小时以上显示小时和分钟。 */
const duration = (seconds: number) => {
  if (seconds < 60) return Math.round(seconds) + " 秒";
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return minutes + " 分钟";
  const rest = minutes % 60;
  return Math.floor(minutes / 60) + " 小时" + (rest ? " " + rest + " 分" : "");
};
const DAY = 86400000;
type KpiItem = {
  label: string;
  value: ReactNode;
  hint?: ReactNode;
  icon?: string;
  tone?: Tone;
  ring?: number | null;
};
function Kpis({ items }: { items: KpiItem[] }) {
  return (
    <dl
      className="kpis"
      style={
        { "--cols": Math.max(3, Math.min(6, items.length)) } as CSSProperties
      }
    >
      {items.map((k, i) => (
        <Kpi key={k.label} index={i} {...k} />
      ))}
    </dl>
  );
}

/** 把逐日数据按区间长度汇总为日、周、月或年，返回柱状图的列。 */
function series(
  rows: [string, ...number[]][],
  start: string,
  end: string,
  today: string,
  width = rows[0] ? rows[0].length - 1 : 1,
) {
  const { list, unit, unitName } = reportBuckets(start, end, 45);
  const sums = new Map<string, number[]>();
  for (const [day, ...values] of rows) {
    const key = normalizePlanDate(unit, day);
    const sum = sums.get(key) ?? values.map(() => 0);
    values.forEach((v, i) => (sum[i] += v));
    sums.set(key, sum);
  }
  const current = normalizePlanDate(unit, today);
  const bins: Bin[] = list.map((bucket) => ({
    ...bucket,
    values: sums.get(bucket.key) ?? Array.from({ length: width }, () => 0),
    current: bucket.key === current,
  }));
  return { unit: unitName, bins };
}

function LifeReport({ profile, today }: { profile: Life; today: string }) {
  const b = balance(profile, today);
  const date = new Date(today);
  const month = date.getUTCMonth(),
    year = date.getUTCFullYear();
  const until = (month: number) =>
    Math.round((Date.UTC(year, month, 1) - date.getTime()) / DAY) - 1;
  const weekday = (date.getUTCDay() + 6) % 7;
  const monthDays = new Date(Date.UTC(year, month + 1, 0)).getUTCDate();
  const yearDays = (Date.UTC(year + 1, 0, 1) - Date.UTC(year, 0, 1)) / DAY;
  const dayOfYear = (date.getTime() - Date.UTC(year, 0, 1)) / DAY + 1;
  const rows: [string, number, Tone][] = [
    ["人生", b.calendar, "violet"],
    ["今年", dayOfYear / yearDays, "blue"],
    ["本月", date.getUTCDate() / monthDays, "teal"],
    ["本周", (weekday + 1) / 7, "amber"],
  ];
  return (
    <>
      <Kpis
        items={[
          {
            label: "年龄",
            value: b.age + " 岁",
            icon: "life",
            tone: "violet",
          },
          { label: "目标年限", value: profile.years + " 年", tone: "slate" },
          {
            label: "剩余",
            value: b.over
              ? "已超过目标"
              : formatNumber(Math.floor(b.left)) + " 天",
            tone: "blue",
          },
          {
            label: "清醒时间",
            value: b.awake.toLocaleString() + " 小时",
            tone: "teal",
          },
          ...(b.retired === undefined
            ? []
            : [
                {
                  label: "距退休",
                  value: formatNumber(Math.floor(b.retired)) + " 天",
                  tone: "amber" as Tone,
                },
              ]),
        ]}
      />
      <div className="insights life-overview">
        <Insight title="时间进度" icon="timer" tone="violet">
          <div className="life-progress">
            {rows.map(([name, value, tone], i) => (
              <div key={name} style={{ "--i": i } as CSSProperties}>
                <span>{name}</span>
                <Meter value={value} max={1} tone={tone} />
                <b>{pct(value)}</b>
              </div>
            ))}
          </div>
          <p className="chart-note">
            按库日期 {today} 计算，今日之后本周还剩 {6 - weekday} 天，本月{" "}
            {until(month + 1)} 天，今年 {until(12)} 天。可支配时间按剩余天数 ×
            每日清醒 {24 - profile.sleep} 小时估算。
          </p>
        </Insight>
        <Insight
          title="人生曲线"
          icon="activity"
          tone="violet"
          index={1}
          note={`差值 ${((b.felt - b.calendar) * 100).toFixed(1)} 个百分点`}
        >
          <Legend
            items={[
              {
                key: "calendar",
                name: "日历进度",
                tone: "slate",
                value: pct(b.calendar),
              },
              {
                key: "felt",
                name: "感知进度",
                tone: "violet",
                value: pct(b.felt),
              },
            ]}
          />
          <svg
            className="life-curve"
            viewBox="0 0 400 125"
            role="img"
            aria-label="日历进度直线和感知进度示意曲线"
          >
            {[8, 35, 62, 89, 116].map((y) => (
              <line
                key={y}
                className="life-grid"
                x1="8"
                x2="392"
                y1={y}
                y2={y}
              />
            ))}
            <path className="life-calendar" d="M8 116L392 8" />
            <polyline
              className="life-felt"
              points={Array.from({ length: 101 }, (_, i) =>
                [
                  8 + i * 3.84,
                  116 -
                    (108 * Math.log1p((i * profile.years) / 100)) /
                      Math.log1p(profile.years),
                ].join(","),
              ).join(" ")}
            />
            <circle
              className="life-now"
              cx={8 + b.calendar * 384}
              cy={116 - 108 * b.felt}
              r={4}
            />
          </svg>
          <p className="chart-note">
            虚线为日历进度。感知曲线按 ln(1 + 日历进度 × 目标年限) ÷ ln(1 +
            目标年限) 绘制，仅供示意。
          </p>
        </Insight>
      </div>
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
  const library = getLibraryId();
  const scope = libraryScope();
  const [profile, save] = useState(() => loadLife(library, scope));
  useEffect(() => {
    const sync = (e: StorageEvent) => {
      if (
        e.key === null ||
        e.key === `life.${library}` ||
        e.key.startsWith(`life.${library}.`)
      )
        save(loadLife(library, scope));
    };
    window.addEventListener("storage", sync);
    return () => window.removeEventListener("storage", sync);
  }, [library, scope]);
  const [editing, open] = useState(false);
  const [error, fail] = useState("");
  const { focus: f, habits: h, dates, words, activity: a } = data;
  const links: Record<string, string> = {};
  if (f) links.focus = "专注";
  if (h) links.habits = "打卡";
  if (dates) links.dates = "倒数纪念";
  if (words) links.words = "字数";
  if (a) links.activity = "活跃时段";
  if (profile) links.balance = "人生余额";
  const target = params.get("view") || "";
  const requested = target === "curve" ? "balance" : target;
  const view = Object.hasOwn(links, requested)
    ? requested
    : Object.keys(links)[0];
  const length = spanDays(start, end);
  function select(key: string) {
    const next = new URLSearchParams(params);
    next.set("view", key);
    // 数据已在本页加载，切换时让选中项、可见内容和地址栏同步更新。
    set(next, { replace: true, flushSync: true });
  }
  function store(next?: Life) {
    try {
      saveLife(library, next);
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
  const peakHour = (values: number[]) => {
    const peak = Math.max(0, ...values);
    const hour = values.indexOf(peak);
    return peak ? `高峰 ${hour}:00–${hour + 1}:00` : undefined;
  };
  return (
    <section className="time-report">
      <div className="time-options" role="group" aria-label="时间统计视图">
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
        <button
          className="text-button time-life"
          onClick={() => {
            fail("");
            open(true);
          }}
        >
          <Icon name="sliders" />
          人生设置
        </button>
      </div>
      <div className="time-view" key={view}>
        {(view === "words" || view === "activity") && (
          <div className="recording-info">
            <Icon name="history" />
            <div>
              {view === "words" ? (
                <>
                  {words && !Object.keys(words).length && (
                    <strong>本期没有字数变化记录。</strong>
                  )}
                  统计笔记正文和已并入日记的速记的净增字数，删除文字会抵扣。导入、改标题和已有笔记的存量不计入。
                </>
              ) : (
                <>
                  {!a?.minutes && <strong>本期没有活跃编辑记录。</strong>}
                  编辑笔记正文或已并入日记的速记并保存后计入。同一分钟内多次编辑只算一次，阅读、切换页面和完成任务不计入。
                </>
              )}
              <small>
                {checkpoint && `最近于 ${checkpoint} 开启记录。`}
                按资料库时区统计，未开启期间不补记。
              </small>
            </div>
          </div>
        )}
        {view === "focus" &&
          f &&
          (() => {
            const trend = series(
              f.days.map((d): [string, number] => [d.day, d.seconds / 60]),
              start,
              end,
              today,
            );
            return (
              <>
                <Kpis
                  items={[
                    {
                      label: "有效时长",
                      value: duration(f.seconds),
                      icon: "timer",
                      tone: "blue",
                      hint: f.active_days
                        ? "活跃日均 " + duration(f.seconds / f.active_days)
                        : undefined,
                    },
                    {
                      label: "正常完成",
                      value: f.completed,
                      icon: "check",
                      tone: "teal",
                      hint: "共开始 " + f.starts + " 轮",
                    },
                    {
                      label: "中途终止",
                      value: f.stopped,
                      icon: "close",
                      tone: "rose",
                    },
                    {
                      label: "完成率",
                      value: pct(f.completed, f.starts),
                      ring: f.starts ? f.completed / f.starts : null,
                      tone: "violet",
                    },
                    {
                      label: "活跃天数",
                      value: f.active_days,
                      icon: "calendar",
                      tone: "amber",
                      hint: "区间共 " + length + " 天",
                    },
                  ]}
                />
                <div className="insights">
                  <Insight
                    title="专注趋势"
                    note={"分钟 · 按" + trend.unit}
                    icon="chart"
                    tone="blue"
                    span={2}
                    index={0}
                    action={
                      <Link to="/tools/focus">
                        打开专注计时 <Icon name="arrow" />
                      </Link>
                    }
                  >
                    <BarChart
                      label="专注趋势"
                      bins={trend.bins}
                      series={[{ name: "专注", tone: "blue" }]}
                      unit=" 分钟"
                      empty="本期没有专注记录"
                    />
                  </Insight>
                  <Insight
                    title="投入分布"
                    note="按关联对象"
                    icon="layers"
                    tone="violet"
                    span={1}
                    index={1}
                  >
                    <HBars
                      label="投入分布"
                      tone="violet"
                      empty="本期没有专注记录"
                      rows={f.targets.map((r, i) => ({
                        key: i + r.title,
                        label: r.title,
                        title: r.title,
                        value: r.seconds,
                        display: duration(r.seconds),
                      }))}
                    />
                  </Insight>
                  <Insight
                    title="开始时段"
                    note={peakHour(f.hours) ?? "轮次"}
                    icon="history"
                    tone="blue"
                    span={3}
                    index={2}
                  >
                    <HourStrip
                      values={f.hours}
                      label="开始时段"
                      unit=" 轮"
                      tone="blue"
                    />
                  </Insight>
                </div>
              </>
            );
          })()}
        {view === "habits" &&
          h &&
          (() => {
            const trend = series(
              h.days.map((d): [string, number, number] => [
                d.day,
                d.done,
                d.due,
              ]),
              start,
              end,
              today,
              2,
            );
            return (
              <>
                <Kpis
                  items={[
                    {
                      label: "打卡",
                      value: h.done,
                      icon: "check",
                      tone: "teal",
                    },
                    {
                      label: "应打",
                      value: h.due,
                      icon: "calendar",
                      tone: "slate",
                    },
                    {
                      label: "完成率",
                      value: pct(h.done, h.due),
                      ring: h.due ? h.done / h.due : null,
                      tone: "teal",
                    },
                    {
                      label: "全勤天数",
                      value: h.full_days,
                      icon: "spark",
                      tone: "amber",
                    },
                  ]}
                />
                <div className="insights">
                  <Insight
                    title="每日打卡"
                    note={"次数 · 按" + trend.unit}
                    icon="chart"
                    tone="teal"
                    span={2}
                    index={0}
                    action={
                      <Link to="/tools/habits">
                        打开打卡周历 <Icon name="arrow" />
                      </Link>
                    }
                  >
                    <BarChart
                      label="打卡次数"
                      bins={trend.bins}
                      series={[
                        { name: "打卡", tone: "teal" },
                        { name: "应打", tone: "slate" },
                      ]}
                      unit=" 次"
                      empty="本期没有打卡记录"
                      legend={
                        <Legend
                          items={[
                            {
                              key: "done",
                              name: "打卡",
                              tone: "teal",
                              value: h.done,
                            },
                            {
                              key: "due",
                              name: "应打",
                              tone: "slate",
                              value: h.due,
                            },
                          ]}
                        />
                      }
                    />
                  </Insight>
                  <Insight
                    title="各项习惯"
                    icon="tasks"
                    tone="teal"
                    span={1}
                    index={1}
                  >
                    {h.targets.length ? (
                      <ul className="habit-rows">
                        {h.targets.map((t) => (
                          <li key={t.id}>
                            <div>
                              <strong>{t.title}</strong>
                              <span>
                                {t.start_day > end
                                  ? "尚未开始"
                                  : t.done + "/" + t.due}
                              </span>
                            </div>
                            {t.start_day <= end && (
                              <Meter value={t.done} max={t.due} tone="teal" />
                            )}
                            {t.start_day <= end && (
                              <p>
                                <span className="chip" data-tone="amber">
                                  连续 {t.current} 天
                                </span>
                                <span className="chip" data-tone="slate">
                                  最长 {t.longest} 天
                                </span>
                                <small>
                                  {t.due > t.done
                                    ? "漏打 " + (t.due - t.done) + " 次 · "
                                    : ""}
                                  {t.last_day
                                    ? "上次 " + t.last_day
                                    : "暂无打卡"}
                                </small>
                              </p>
                            )}
                          </li>
                        ))}
                      </ul>
                    ) : (
                      <p className="chart-note">还没有习惯</p>
                    )}
                  </Insight>
                </div>
              </>
            );
          })()}
        {view === "dates" && dates && (
          <>
            <Kpis
              items={[
                {
                  label: "今天",
                  value: dates.filter((d) => !d.left).length,
                  icon: "spark",
                  tone: "rose",
                },
                {
                  label: "将到",
                  value: dates.filter((d) => d.left > 0).length,
                  icon: "calendar",
                  tone: "blue",
                },
                {
                  label: "已过",
                  value: dates.filter((d) => d.left < 0).length,
                  icon: "history",
                  tone: "slate",
                },
                {
                  label: "每年重复",
                  value: dates.filter((d) => d.repeated).length,
                  icon: "refresh",
                  tone: "violet",
                },
              ]}
            />
            <div className="insights">
              <Insight
                title="倒数与纪念"
                note={`按库日期 ${today} 排列，不受上方区间限制`}
                icon="calendar"
                tone="rose"
                span={3}
                action={
                  <Link to="/tools/dates">
                    管理纪念日 <Icon name="arrow" />
                  </Link>
                }
              >
                {dates.length ? (
                  <ul className="date-rows">
                    {dates.map((d) => {
                      const tone: Tone = !d.left
                        ? "rose"
                        : d.left > 0
                          ? "blue"
                          : "slate";
                      return (
                        <li key={d.id}>
                          <span className="date-badge" data-tone={tone}>
                            <b>{Number(d.date.slice(8))}</b>
                            <small>{Number(d.date.slice(5, 7))} 月</small>
                          </span>
                          <span className="date-main">
                            <Link to={"/tools/dates?item=" + d.id}>
                              {d.title}
                            </Link>
                            <small>
                              {d.date}
                              {d.repeated ? " · 每年" : ""}
                            </small>
                          </span>
                          {d.task && (
                            <Link
                              className="date-task"
                              to={"/planner?task=" + d.task}
                            >
                              关联日程
                            </Link>
                          )}
                          <span className="date-left" data-tone={tone}>
                            {d.left
                              ? (d.left > 0 ? "还有 " : "已过 ") +
                                Math.abs(d.left) +
                                " 天"
                              : "今天"}
                          </span>
                        </li>
                      );
                    })}
                  </ul>
                ) : (
                  <p className="chart-note">还没有倒数或纪念日。</p>
                )}
              </Insight>
            </div>
          </>
        )}
        {view === "words" &&
          words &&
          (() => {
            const days = Object.keys(words);
            const trend = series(
              Object.entries(words).map(([d, n]): [string, number] => [d, n]),
              start,
              end,
              today,
            );
            const wide = length > 120;
            // 两周以内柱状图已经逐日显示，不再重复日历。
            const calendar = length > 14;
            return (
              <>
                <Kpis
                  items={[
                    {
                      label: "净增字数",
                      value: formatNumber(
                        Object.values(words).reduce((x, y) => x + y, 0),
                      ),
                      icon: "edit",
                      tone: "violet",
                    },
                    {
                      label: "写作天数",
                      value: days.length,
                      icon: "calendar",
                      tone: "blue",
                      hint: "区间共 " + length + " 天",
                    },
                    {
                      label: "本期首次记录",
                      value: days[0] || "—",
                      icon: "history",
                      tone: "slate",
                    },
                  ]}
                />
                <div className="insights">
                  <Insight
                    title="字数变化"
                    note={"净增 · 按" + trend.unit}
                    icon="chart"
                    tone="violet"
                    span={wide || !calendar ? 3 : 2}
                    index={0}
                  >
                    <BarChart
                      label="字数变化"
                      bins={trend.bins}
                      series={[{ name: "净增", tone: "violet" }]}
                      unit=" 字"
                      empty="本期暂无变化"
                    />
                  </Insight>
                  {calendar && (
                    <Insight
                      title="写作日历"
                      icon="calendar"
                      tone="violet"
                      span={wide ? 3 : 1}
                      index={1}
                    >
                      <CalendarHeat
                        start={start}
                        end={end}
                        values={words}
                        label="每日字数热图"
                        unit=" 字"
                        tone="violet"
                      />
                      <HeatLegend tone="violet" note="橙色表示净减少" />
                    </Insight>
                  )}
                </div>
              </>
            );
          })()}
        {view === "activity" &&
          a &&
          (() => {
            const change = a.minutes - a.previous;
            const calendar = length > 14;
            const weekdays = [..."一二三四五六日"].map((s, i) => ({
              key: "w" + i,
              label: "周" + s,
              title: "周" + s,
              values: [
                Object.entries(a.days).reduce(
                  (n, [day, v]) =>
                    n + ((new Date(day).getUTCDay() + 6) % 7 === i ? v : 0),
                  0,
                ),
              ],
            }));
            return (
              <>
                <Kpis
                  items={[
                    {
                      label: "活跃分钟",
                      value: formatNumber(a.minutes),
                      icon: "activity",
                      tone: "amber",
                    },
                    {
                      label: "活跃天数",
                      value: Object.keys(a.days).length,
                      icon: "calendar",
                      tone: "blue",
                      hint: "区间共 " + length + " 天",
                    },
                    {
                      label: "上一等长区间",
                      value: formatNumber(a.previous) + " 分钟",
                      icon: "history",
                      tone: "slate",
                    },
                    {
                      label: "变化",
                      value:
                        (change > 0 ? "+" : "") +
                        formatNumber(change) +
                        " 分钟",
                      tone: change >= 0 ? "teal" : "rose",
                      hint: a.previous
                        ? (change >= 0 ? "增加 " : "减少 ") +
                          pct(Math.abs(change), a.previous)
                        : undefined,
                    },
                  ]}
                />
                <div className="insights">
                  <Insight
                    title="每小时活跃分钟"
                    note={peakHour(a.hours)}
                    icon="history"
                    tone="amber"
                    span={3}
                    index={0}
                  >
                    <HourStrip
                      values={a.hours}
                      label="每小时活跃分钟"
                      unit=" 分钟"
                      tone="amber"
                    />
                  </Insight>
                  <Insight
                    title="星期分布"
                    note="分钟"
                    icon="chart"
                    tone="amber"
                    span={calendar ? 1 : 3}
                    index={1}
                  >
                    <BarChart
                      label="星期分布"
                      bins={weekdays}
                      series={[{ name: "活跃", tone: "amber" }]}
                      unit=" 分钟"
                      empty="本期暂无变化"
                      height={120}
                    />
                  </Insight>
                  {calendar && (
                    <Insight
                      title="活跃日历"
                      icon="calendar"
                      tone="amber"
                      span={2}
                      index={2}
                    >
                      <CalendarHeat
                        start={start}
                        end={end}
                        values={a.days}
                        label="每日活跃分钟"
                        unit=" 分钟"
                        tone="amber"
                      />
                      <HeatLegend tone="amber" />
                    </Insight>
                  )}
                </div>
              </>
            );
          })()}
        {profile && view === "balance" && (
          <LifeReport profile={profile} today={today} />
        )}
      </div>
      {(!words || !a || !view) && (
        <p className="time-hint">
          {[!words && "字数变化", !a && "活跃分钟"].filter(Boolean).join("和")}
          记录已关闭，可在 <Link to="/settings/features">功能管理</Link> 单独开启。
        </p>
      )}
      {editing && (
        <Modal title="人生设置" onClose={() => open(false)}>
          <p>
            仅保存在当前浏览器和访问地址下，重启后仍可使用。清除站点数据或使用无痕窗口可能丢失设置。
          </p>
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

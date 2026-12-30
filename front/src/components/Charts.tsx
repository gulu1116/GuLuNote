import {
  useLayoutEffect,
  useRef,
  type ComponentProps,
  type CSSProperties,
  type ReactNode,
} from "react";
import { DAY_MS, mondayIndex, utcDay } from "../lib/plan-date";
import { Link } from "react-router-dom";
import { CardIcon, type Tone } from "./Primitives";

/* 报表与工作台共用的卡片、指标和图表。只用 CSS 与少量 SVG，样式见 styles/charts.css。 */

const vars = (values: Record<string, string | number>) =>
  values as CSSProperties;

/** 取不小于 value 的整齐刻度；计数类数据保证中线也是整数。 */
function niceCeiling(value: number, integer: boolean) {
  if (!(value > 0)) return integer ? 2 : 1;
  const power = 10 ** Math.floor(Math.log10(value));
  const step =
    [1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10].find(
      (s) => s * power >= value * (1 - 1e-9),
    ) ?? 10;
  let top = Number((step * power).toPrecision(6));
  if (integer) {
    top = Math.max(2, Math.ceil(top));
    if (top % 2) top += 1;
  }
  return top;
}

export const formatNumber = (n: number) =>
  (Number.isInteger(n) ? n : Number(n.toFixed(1))).toLocaleString("zh-CN");

export const percentage = (n: number, d = 1) =>
  d ? ((100 * n) / d).toFixed(1).replace(/\.0$/, "") + "%" : "—";

export function rate(n: number, total: number) {
  return { value: percentage(n, total), ring: total ? n / total : null };
}

export function Insight({
  title,
  icon,
  tone,
  note,
  action,
  span,
  index = 0,
  label,
  className = "",
  children,
}: {
  title: ReactNode;
  icon?: string;
  tone?: Tone;
  note?: ReactNode;
  action?: ReactNode;
  span?: 1 | 2 | 3;
  index?: number;
  label?: string;
  className?: string;
  children: ReactNode;
}) {
  return (
    <section
      className={"insight rise-in " + className}
      data-span={span}
      style={vars({ "--i": index })}
      aria-label={label}
    >
      <header className="insight-head">
        {icon && <CardIcon name={icon} tone={tone} small />}
        <h2>{title}</h2>
        {note && <small>{note}</small>}
        {action && <span className="insight-action">{action}</span>}
      </header>
      {children}
    </section>
  );
}

function fraction(n: number) {
  return Math.max(0, Math.min(1, n));
}

function Ring({
  value,
  tone,
}: {
  value: number | null;
  tone: Tone;
}) {
  const pct =
    value == null || !Number.isFinite(value)
      ? null
      : fraction(value) * 100;
  return (
    <svg
      className="ring"
      viewBox="0 0 42 42"
      style={{ width: 44, height: 44 }}
      data-tone={tone}
      aria-hidden="true"
    >
      <circle className="ring-track" cx="21" cy="21" r="15.915" />
      {pct !== null && pct > 0 && (
        <circle
          className="ring-fill"
          cx="21"
          cy="21"
          r="15.915"
          strokeDasharray={`${pct} ${100 - pct}`}
          strokeDashoffset="25"
        />
      )}
    </svg>
  );
}

/** 可选择的指标使用按钮，静态指标保留描述列表语义。 */
export function Kpis({
  items,
  selected,
  onSelect,
}: {
  items: {
    label: string;
    value: ReactNode;
    hint?: ReactNode;
    icon?: string;
    tone?: Tone;
    ring?: number | null;
  }[];
  selected?: string;
  onSelect?: (index: number) => void;
}) {
  const Group = onSelect ? "div" : "dl";
  const Card = onSelect ? "button" : "div";
  const Head = onSelect ? "span" : "dt";
  const Main = onSelect ? "span" : "dd";
  const Hint = onSelect ? "small" : "dd";
  return (
    <Group
      className="kpis"
      style={vars({ "--cols": Math.max(3, Math.min(6, items.length)) })}
    >
      {items.map(({ label, value, icon, tone = "accent", ring, hint }, i) => (
        <Card
          key={label}
          type={onSelect ? "button" : undefined}
          className="kpi rise-in"
          data-tone={tone}
          aria-pressed={onSelect ? selected === label : undefined}
          onClick={onSelect && (() => onSelect(i))}
          style={vars({ "--i": i })}
        >
          <Head className="kpi-head">
            {icon && <CardIcon name={icon} tone={tone} small />}
            <span>{label}</span>
          </Head>
          <Main className="kpi-main">
            <strong>{value}</strong>
            {ring !== undefined && <Ring value={ring} tone={tone} />}
          </Main>
          {hint !== undefined && <Hint className="kpi-hint">{hint}</Hint>}
        </Card>
      ))}
    </Group>
  );
}

type Series = { name: string; tone: Tone };
export type Bin = {
  key: string;
  /** 横轴上的短标签 */
  label: string;
  /** 完整的日期或区间，用于提示和读屏 */
  title: string;
  values: number[];
  current?: boolean;
  future?: boolean;
  to?: string;
};

function legendItem(
  { key, tone }: { key: string; tone: Tone },
  body: ReactNode,
  select?: (key: string) => void,
  pressed = false,
) {
  const Entry = select ? "button" : "span";
  return (
    <li key={key}>
      <Entry
        type={select ? "button" : undefined}
        data-tone={tone}
        aria-pressed={select ? pressed : undefined}
        onClick={select && (() => select(key))}
      >
        <i aria-hidden="true" />
        {body}
      </Entry>
    </li>
  );
}

export function Legend({
  items,
  onSelect,
  selected,
}: {
  items: { key: string; name: string; tone: Tone; value?: ReactNode }[];
  onSelect?: (key: string) => void;
  selected?: string;
}) {
  return (
    <ul className="chart-legend">
      {items.map((item) =>
        legendItem(
          item,
          <>
            {item.name}
            {item.value !== undefined && <b>{item.value}</b>}
          </>,
          onSelect,
          selected === item.key,
        ),
      )}
    </ul>
  );
}

function useLatestPeriod(start?: string, end?: string) {
  const box = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const el = box.current;
    if (el) el.scrollLeft = el.scrollWidth;
  }, [start, end]);
  return box;
}

/** 柱状图：可多序列并列；数据密集时只隔几列标注，悬停或选中时显示数值。 */
export function BarChart({
  label,
  bins,
  series,
  unit = "",
  empty = "本期没有记录",
  height = 150,
  legend,
  onSelect,
  isSelected,
}: {
  label: string;
  bins: Bin[];
  series: Series[];
  unit?: string;
  empty?: string;
  height?: number;
  legend?: ReactNode;
  onSelect?: (bin: number, series: number) => void;
  isSelected?: (bin: number, series: number) => boolean;
}) {
  const columns = useLatestPeriod(bins[0]?.key, bins.at(-1)?.key);
  const Slot = onSelect ? "button" : "span";
  let peak = 0;
  let integer = true;
  let signed = false;
  let inline = bins.length * series.length <= 16;
  const labels = bins.map((bin) =>
    bin.values.map((v) => {
      peak = Math.max(peak, Math.abs(v));
      if (v < 0) signed = true;
      if (!Number.isInteger(v)) integer = false;
      const label = formatNumber(v);
      if (label.length > 3) inline = false;
      return label;
    }),
  );
  const top = niceCeiling(peak, integer);
  const ticks = signed ? [top, 0, -top] : [top, top / 2, 0];
  // 让最新一列总有标签，其余每隔若干列标注一次。
  const every = Math.max(1, Math.ceil(bins.length / 8));
  return (
    <div
      className="bar-chart"
      data-signed={signed || undefined}
      style={vars({ "--plot": height + "px" })}
    >
      {legend}
      <div className="bar-plot" role="group" aria-label={label}>
        <div className="bar-grid" aria-hidden="true">
          {ticks.map((v, i) => (
            <span key={i}>
              <em>{formatNumber(v)}</em>
            </span>
          ))}
        </div>
        <div
          className="bar-cols"
          ref={columns}
          style={vars({ "--series": series.length })}
          data-selectable={!!onSelect || undefined}
          data-inline={inline || undefined}
          data-multi={series.length > 1 || undefined}
        >
          {bins.map((bin, i) => {
            const captions = labels[i].map(
              (value, s) => series[s].name + " " + value,
            );
            const slots = bin.values.map((v, s) => {
              const title = `${bin.title} · ${captions[s]}${unit}`;
              return (
                <Slot
                  key={s}
                  type={onSelect ? "button" : undefined}
                  className="bar-slot"
                  data-tone={series[s].tone}
                  data-zero={v === 0 || undefined}
                  data-negative={v < 0 || undefined}
                  style={vars({ "--v": Math.min(1, Math.abs(v) / top) })}
                  title={title}
                  aria-label={onSelect ? title : undefined}
                  aria-pressed={
                    onSelect ? (isSelected?.(i, s) ?? false) : undefined
                  }
                  onClick={onSelect && (() => onSelect(i, s))}
                >
                  <i className="bar-fill" />
                  <b className="bar-value">{labels[i][s]}</b>
                </Slot>
              );
            });
            const column = (
              <>
                <span
                  className="bar-slots"
                  aria-hidden={onSelect ? undefined : true}
                >
                  {slots}
                </span>
                <span className="bar-tick" aria-hidden="true">
                  <span>
                    {(bins.length - 1 - i) % every === 0 ? bin.label : ""}
                  </span>
                </span>
                {!onSelect && (
                  <span className="sr">
                    {bin.title}：{captions.join("，")}
                  </span>
                )}
              </>
            );
            const common = {
              className: "bar-col",
              "data-current": bin.current || undefined,
              "data-future": bin.future || undefined,
              style: vars({ "--i": i }),
            };
            return bin.to && !onSelect ? (
              <Link key={bin.key} to={bin.to} {...common}>
                {column}
              </Link>
            ) : (
              <div key={bin.key} {...common}>
                {column}
              </div>
            );
          })}
        </div>
        {peak === 0 && <p className="chart-empty">{empty}</p>}
      </div>
    </div>
  );
}

type BarPanel = Pick<ComponentProps<typeof Insight>, "note" | "action" | "tone" | "span" | "index"> &
  Omit<ComponentProps<typeof BarChart>, "label"> & { title: string; label?: string };

export function BarInsight({
  title, label = title, note, action, tone, span = 2, index, ...bars
}: BarPanel) {
  return (
    <Insight
      title={title}
      note={note}
      icon="chart"
      tone={tone ?? bars.series[0]?.tone}
      span={span}
      index={index}
      action={action}
    >
      <BarChart label={label} {...bars} />
    </Insight>
  );
}

export type Segment = { key: string; name: string; value: number; tone: Tone };

/** 环形构成图，图例可点选。 */
export function Donut({
  label,
  segments,
  center,
  sub,
  onSelect,
  isSelected,
}: {
  label: string;
  segments: Segment[];
  center: ReactNode;
  sub?: ReactNode;
  onSelect?: (key: string) => void;
  isSelected?: (key: string) => boolean;
}) {
  const total = segments.reduce((s, x) => s + x.value, 0);
  const shown = segments.filter((s) => s.value > 0);
  const gap = shown.length > 1 ? 1.4 : 0;
  let start = 0;
  const arcs = shown.map((s, i) => {
    const share = (s.value / total) * 100;
    const space = Math.min(gap, share / 3);
    const length = share - space;
    const arc = (
      <circle
        key={s.key}
        className="donut-arc"
        data-tone={s.tone}
        data-active={isSelected?.(s.key) || undefined}
        cx="21"
        cy="21"
        r="15.915"
        strokeDasharray={`${length} ${100 - length}`}
        strokeDashoffset={25 - start - space / 2}
        onClick={onSelect && (() => onSelect(s.key))}
        data-interactive={!!onSelect || undefined}
        style={vars({ "--i": i })}
      />
    );
    start += share;
    return arc;
  });
  return (
    <div className="donut">
      <div className="donut-figure">
        <svg viewBox="0 0 42 42" aria-hidden="true">
          <circle className="donut-track" cx="21" cy="21" r="15.915" />
          {total > 0 && arcs}
        </svg>
        <div className="donut-center">
          <strong>{center}</strong>
          {sub && <small>{sub}</small>}
        </div>
      </div>
      <ul className="donut-legend" aria-label={label}>
        {segments.map((s) =>
          legendItem(
            s,
            <>
              <span className="donut-name">{s.name}</span>
              <b>{formatNumber(s.value)}</b>
              <small>
                {total ? Math.round((s.value * 100) / total) + "%" : "—"}
              </small>
            </>,
            onSelect,
            onSelect && isSelected?.(s.key),
          ),
        )}
      </ul>
    </div>
  );
}

type BarRow = {
  key: string;
  title: string;
  sub?: ReactNode;
  value: number;
  /** 有上限时按 value / max 画，否则按所有行的最大值画。 */
  max?: number;
  display: ReactNode;
  tone: Tone;
  to?: string;
};

/** 横向条形排行，适合项目进度和领域规模。 */
export function HBars({
  rows,
  label,
  empty,
}: {
  rows: BarRow[];
  label: string;
  empty: string;
}) {
  if (!rows.length) return <p className="chart-note">{empty}</p>;
  const peak = rows.reduce((max, row) => Math.max(max, row.value), 1);
  return (
    <ul className="hbars" aria-label={label}>
      {rows.map((r, i) => {
        const ratio =
          r.max !== undefined ? (r.max ? r.value / r.max : 0) : r.value / peak;
        const body = (
          <>
            <span className="hbar-label">
              <span>{r.title}</span>
              {r.sub && <small>{r.sub}</small>}
            </span>
            <span className="hbar-value">{r.display}</span>
            <span
              className="hbar-track"
              data-tone={r.tone}
              aria-hidden="true"
            >
              <i style={vars({ "--v": fraction(ratio) })} />
            </span>
          </>
        );
        return (
          <li key={r.key} style={vars({ "--i": i })}>
            {r.to ? (
              <Link to={r.to} title={r.title}>
                {body}
              </Link>
            ) : (
              <div title={r.title}>{body}</div>
            )}
          </li>
        );
      })}
    </ul>
  );
}

export function Meter({
  value,
  max,
  tone,
}: {
  value: number;
  max: number;
  tone: Tone;
}) {
  const ratio = max > 0 ? fraction(value / max) : 0;
  return (
    <span
      className="meter"
      data-tone={tone}
      aria-hidden="true"
    >
      <i style={vars({ "--v": ratio })} />
    </span>
  );
}

/** 一天 24 小时的热度条。 */
export function HourlyInsight({
  values,
  label,
  unit,
  tone,
  empty,
  index,
}: {
  values: number[];
  label: string;
  unit: string;
  tone: Tone;
  empty?: string;
  index?: number;
}) {
  const peak = Math.max(0, ...values);
  const busiest = values.indexOf(peak);
  const note = peak ? `高峰 ${busiest}:00–${busiest + 1}:00` : empty;
  return (
    <Insight title={label} note={note} icon="history" tone={tone} span={3} index={index}>
      <div className="hours" data-tone={tone}>
        <div
          className="hours-cells"
          role="img"
          aria-label={
            label +
            "：" +
            (peak
              ? `最多在 ${busiest} 时，${formatNumber(peak)}${unit}`
              : "暂无记录")
          }
        >
          {values.map((v, h) => (
            <span
              key={h}
              title={`${h}:00–${h + 1}:00 · ${formatNumber(v)}${unit}`}
              data-zero={!v || undefined}
              style={vars({ "--v": peak ? v / peak : 0, "--i": h })}
            />
          ))}
        </div>
        <div className="hours-axis" aria-hidden="true">
          {[0, 6, 12, 18, 24].map((h) => (
            <span key={h}>{h}</span>
          ))}
        </div>
      </div>
    </Insight>
  );
}

/** 按周排列的日历热力图，最新的一周在右侧，超出宽度时横向滚动。 */
export function CalendarInsight({
  title,
  span,
  index,
  note,
  start,
  end,
  values,
  label,
  unit,
  tone,
}: {
  title: string;
  span: 1 | 2 | 3;
  index: number;
  note?: string;
  start: string;
  end: string;
  values: Record<string, number>;
  label: string;
  unit: string;
  tone: Tone;
}) {
  const box = useLatestPeriod(start, end);
  const first = Date.parse(start),
    last = Date.parse(end);
  const cursor = new Date(first);
  const offset = mondayIndex(cursor);
  const cells: (string | null)[] = [];
  for (let t = first - offset * DAY_MS; t <= last; t += DAY_MS) {
    cursor.setTime(t);
    cells.push(t < first ? null : utcDay(cursor));
  }
  while (cells.length % 7) cells.push(null);
  const weeks = cells.length / 7;
  let peak = 1;
  let recorded = 0;
  for (const day of Object.keys(values)) {
    peak = Math.max(peak, Math.abs(values[day]));
    if (day >= start && day <= end) recorded++;
  }
  const starts: { col: number; month: string }[] = [];
  for (let w = 0; w < weeks; w++) {
    const month = cells[w ? w * 7 : offset]?.slice(0, 7);
    if (month && month !== starts.at(-1)?.month) starts.push({ col: w, month });
  }
  // 相邻两个月的标签太近时只保留后一个；第一个标签和一月带上年份。
  const months = starts
    .filter((m, i) => !(starts[i + 1] && starts[i + 1].col - m.col < 3))
    .map((m, i) => {
      const n = Number(m.month.slice(5));
      return {
        col: m.col,
        key: m.month,
        text: i === 0 || n === 1 ? `${m.month.slice(2, 4)}年${n}月` : `${n}月`,
      };
    });
  return (
    <Insight title={title} icon="calendar" tone={tone} span={span} index={index}>
      <div className="heat" data-tone={tone} ref={box}>
        <div className="heat-inner">
          <div
            className="heat-months"
            aria-hidden="true"
            style={vars({ "--weeks": weeks })}
          >
            {months.map((m) => (
              <span key={m.key} style={{ gridColumn: m.col + 1 }}>
                {m.text}
              </span>
            ))}
          </div>
          <div className="heat-days" aria-hidden="true">
            {["一", "", "三", "", "五", "", ""].map((d, i) => (
              <span key={i}>{d}</span>
            ))}
          </div>
          <div
            className="heat-grid"
            role="img"
            aria-label={`${label}：${recorded} 天有记录`}
          >
            {cells.map((day, i) => {
              if (!day) return <span key={"x" + i} data-empty />;
              const v = values[day];
              const level = v
                ? Math.max(1, Math.ceil((Math.abs(v) / peak) * 4))
                : 0;
              return (
                <span
                  key={day}
                  data-level={level}
                  data-negative={v < 0 || undefined}
                  title={`${day} · ${v === undefined ? "无记录" : formatNumber(v) + unit}`}
                  style={vars({ "--i": Math.floor(i / 7) })}
                />
              );
            })}
          </div>
        </div>
      </div>
      <div className="heat-legend" data-tone={tone}>
        <span aria-hidden="true">少</span>
        {[0, 1, 2, 3, 4].map((l) => (
          <i key={l} data-level={l} aria-hidden="true" />
        ))}
        <span aria-hidden="true">多</span>
        {note && <em>{note}</em>}
      </div>
    </Insight>
  );
}

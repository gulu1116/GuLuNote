import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../data/session";
import { useLibrary } from "../data/context";
import { useLibraryDay } from "../hooks/library-day";
import { normalizePlanDate, shiftPlanDate } from "../lib/domain";
import { BarChart, Legend, type Bin } from "./Charts";
import { CardIcon, Icon } from "./Primitives";

type Counts = { total: number; days: Record<string, number> };
type Snapshot = {
  start: string;
  end: string;
  completed: Counts;
  edited: Counts;
};
const names = "一二三四五六日";
const short = (day: string) =>
  Number(day.slice(5, 7)) + "/" + Number(day.slice(8));

/** 工作台的本周节奏：按天统计完成的任务和编辑过的笔记，点某一天进入当天的报表。 */
export function WeekRhythm() {
  const { data } = useLibrary();
  const day = useLibraryDay(data?.preferences.timezone);
  const [report, set] = useState<Snapshot>();
  const [failed, fail] = useState(false);
  const [attempt, retry] = useState(0);
  const read = useRef(0);
  // 勾选任务或保存笔记后重读；连续变化合并为一次请求。
  const generation = data?.listingGeneration;
  const tasks = data?.tasks;
  const loaded = useRef(false);
  useEffect(() => {
    const controller = new AbortController();
    const timer = setTimeout(
      () => {
        fail(false);
        read.current = Date.now();
        api<Snapshot>("/reports/week", { signal: controller.signal })
          .then((r) => {
            if (controller.signal.aborted) return;
            loaded.current = true;
            set(r);
          })
          .catch(() => {
            if (!controller.signal.aborted) fail(true);
          });
      },
      loaded.current ? 800 : 0,
    );
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [day, attempt, generation, tasks]);
  useEffect(() => {
    // 回到页面时补读一次，间隔至少一分钟。
    const refresh = () => {
      if (!document.hidden && Date.now() - read.current > 60000)
        retry((n) => n + 1);
    };
    window.addEventListener("focus", refresh);
    document.addEventListener("visibilitychange", refresh);
    return () => {
      window.removeEventListener("focus", refresh);
      document.removeEventListener("visibilitychange", refresh);
    };
  }, []);
  const monday = report?.start ?? normalizePlanDate("week", day);
  const now = report?.end ?? day;
  const days = Array.from({ length: 7 }, (_, i) =>
    shiftPlanDate("day", monday, i),
  );
  const bins: Bin[] = days.map((day, i) => ({
    key: day,
    label: names[i],
    title: `${short(day)} 周${names[i]}`,
    values: [report?.completed.days[day] ?? 0, report?.edited.days[day] ?? 0],
    current: day === now,
    future: day > now,
    to:
      day > now
        ? undefined
        : "/reports?" +
          new URLSearchParams({ tab: "task", start: day, end: day }),
  }));
  return (
    <section className="glass home-rhythm" aria-label="本周节奏">
      <div className="home-card-head">
        <strong>
          <CardIcon name="activity" tone="rose" />
          本周节奏
        </strong>
        <small>
          {short(monday)} – {short(days[6])}
        </small>
        <Link
          to={
            "/reports?" +
            new URLSearchParams({
              tab: "task",
              range: "week",
              start: monday,
              end: now,
            })
          }
        >
          报表 <Icon name="arrow" />
        </Link>
      </div>
      {failed ? (
        <p className="chart-note">
          暂时无法读取本周统计。
          <button className="text-button" onClick={() => retry((n) => n + 1)}>
            重试
          </button>
        </p>
      ) : !report ? (
        <div className="rhythm-skeleton" role="status">
          <span className="sr">正在读取本周统计…</span>
        </div>
      ) : (
        <BarChart
          label="本周每天完成的任务和编辑的笔记"
          bins={bins}
          series={[
            { name: "完成任务", tone: "teal" },
            { name: "编辑笔记", tone: "violet" },
          ]}
          height={96}
          empty="本周还没有记录"
          legend={
            <Legend
              items={[
                {
                  key: "done",
                  name: "完成任务",
                  tone: "teal",
                  value: report.completed.total,
                },
                {
                  key: "edit",
                  name: "编辑笔记",
                  tone: "violet",
                  value: report.edited.total,
                },
              ]}
            />
          }
        />
      )}
    </section>
  );
}

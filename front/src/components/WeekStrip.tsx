import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { useLibraryDay } from "../hooks/library-day";
import { useLibrary } from "../data/context";
import { capabilities } from "../data/session";
import { useDiary } from "../captures/Diary";
import { workspace } from "../data/workspace";
import { normalizePlanDate, shiftPlanDate } from "../lib/domain";
import { PeriodButton } from "../captures/Periods";
import { Icon } from "./Primitives";

export function WeekStrip() {
  const { data } = useLibrary();
  const navigate = useNavigate();
  const zone = data?.preferences.timezone;
  const now = useLibraryDay(zone);
  const [picked, pick] = useState("");
  const { open, opening, confirmation } = useDiary();
  const day = picked || now;
  const monday = normalizePlanDate("week", day);
  return (
    <section className="week-strip" aria-label="本周日历">
      {day === now ? (
        <strong className="week-back">{Number(day.slice(5, 7))} 月</strong>
      ) : (
        <button
          className="week-back"
          title="回到今天"
          aria-label="回到今天"
          onClick={() => pick("")}
        >
          今天
        </button>
      )}
      <button
        className="week-prev"
        aria-label="上一周"
        onClick={() => pick(shiftPlanDate("day", day, -7))}
      >
        <Icon name="chevron-left" />
      </button>
      <div className="week-days">
        {[..."一二三四五六日"].map((name, i) => {
          const d = shiftPlanDate("day", monday, i);
          return (
            <button
              key={d}
              aria-current={d === now ? "date" : undefined}
              aria-pressed={d === day}
              aria-label={d + " 星期" + name}
              onClick={() => pick(d === now ? "" : d)}
            >
              <small>{name}</small>
              <strong>{Number(d.slice(-2))}</strong>
            </button>
          );
        })}
      </div>
      <button
        className="week-next"
        aria-label="下一周"
        onClick={() => pick(shiftPlanDate("day", day, 7))}
      >
        <Icon name="chevron-right" />
      </button>
      <div className="week-links">
        <button disabled={opening} onClick={() => void open(day)}>
          {day === now
            ? "今日日记"
            : Number(day.slice(5, 7)) + "/" + Number(day.slice(-2)) + " 日记"}
        </button>
        {workspace().planner !== false && (
          <button onClick={() => navigate("/planner?view=day&date=" + day)}>
            当日计划
          </button>
        )}
        {capabilities()?.habits_enabled && day <= now && (
          <button onClick={() => navigate("/tools/habits?day=" + day)}>
            打卡
          </button>
        )}
        <PeriodButton day={day} />
      </div>
      {confirmation}
    </section>
  );
}

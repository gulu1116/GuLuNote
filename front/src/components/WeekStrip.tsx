import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { today } from "../data/types";
import { useLibrary } from "../data/context";
import {
  api,
  capabilities,
  ensureServerNote,
  writeRecoverable,
} from "../data/server";
import { workspace } from "../data/workspace";
import { normalizePlanDate, shiftPlanDate } from "../lib/domain";
import { scope, message } from "../captures/client";
import { PeriodButton } from "../captures/Periods";
import { Icon, Modal } from "./Primitives";

export function WeekStrip() {
  const { data, replace, notify } = useLibrary();
  const navigate = useNavigate();
  const zone = data?.preferences.timezone;
  const [now, tick] = useState(() => today(zone));
  const [picked, pick] = useState("");
  const [busy, lock] = useState(false);
  const [confirm, ask] = useState("");
  useEffect(() => {
    const update = () => tick(today(zone));
    update();
    const id = setInterval(update, 30000);
    window.addEventListener("focus", update);
    return () => {
      clearInterval(id);
      window.removeEventListener("focus", update);
    };
  }, [zone]);
  const day = picked || now;
  const monday = normalizePlanDate("week", day);
  async function diary(key: string, create = false) {
    if (busy) return;
    lock(true);
    try {
      const result = create
        ? await writeRecoverable("/day-records/" + key + "/open", scope(), key)
        : await api("/day-records/" + key);
      if (result.projection_state === "trashed") {
        navigate("/trash");
        return;
      }
      if (!result.note_id) {
        ask(key);
        return;
      }
      replace(await ensureServerNote(result.note_id, true));
      ask("");
      navigate("/notes/" + result.note_id);
    } catch (e) {
      notify(message(e));
    } finally {
      lock(false);
    }
  }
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
        <button disabled={busy} onClick={() => void diary(day)}>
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
      {confirm && (
        <Modal title="新建日记" onClose={() => ask("")}>
          <p>{confirm} 还没有日记。</p>
          <div className="action-row">
            <button
              className="primary"
              disabled={busy}
              onClick={() => void diary(confirm, true)}
            >
              创建并打开
            </button>
            <button className="secondary" onClick={() => ask("")}>
              取消
            </button>
          </div>
        </Modal>
      )}
    </section>
  );
}

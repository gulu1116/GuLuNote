import { useField, useToolEdit, useToolForm, useToolLink, useToolOperation } from "../hooks/tool-draft";
import {
  primaryButton,
  secondaryButton,
  plainButton,
} from "../components/buttons";
import {
  formInput,
  formSubmit,
  fixedSelect,
  textOption,
} from "../components/options";
import { useSearchParams } from "react-router-dom";
import { useRef, useState } from "react";
import { Icon, Modal } from "../components/Primitives";
import { mondayIndex, moveDay } from "../lib/plan-date";
import { type Clock, useRoutine, percent } from "./shared";
import { ask as askConfirm } from "../lib/confirm";

type Habit = {
  id: string;
  revision: number;
  title: string;
  remark: string;
  area_id: string | null;
  icon: string;
  start_day: string;
  end_day: string | null;
  status: "active" | "archived" | "paused";
  current: number;
  longest: number;
  rule: { from: string; weekdays: number[] };
  cells: Record<string, string | null>;
  impact: { count: number; dates: string[]; preview: string } | null;
};
type State = Clock & {
  areas: { id: string; title: string }[] | null;
  period: boolean;
  diary: string;
  days: string[];
  calendar: string[];
  targets: Habit[];
  week: {
    done: number;
    due: number;
    days: { day: string; done: number; due: number }[];
    full_days: number;
  };
};
const labels = { active: "在用", paused: "暂停", archived: "已归档" };
const weekdays = [..."一二三四五六日"];
const title = (r: Habit) => [r.icon, r.title].filter(Boolean).join(" ");
const identity = (r: Habit) => ({ id: r.id, revision: r.revision });
const done = (row: Habit, day: string) => typeof row.cells[day] === "string";

export default function Habits() {
  const [params] = useSearchParams();
  const form = useToolForm();
  const operation = useToolOperation();
  const link = useToolLink(params);
  const [week, setWeek] = useField("week", link?.get("day") || "");
  const [month, setMonth] = useField("month", "");
  const [view, setView] = useField<"grid" | "list" | "manage">("view", "grid");
  const calendar = useRef<HTMLElement>(null);
  const [selected, setSelected] = useField("selected", "");
  const [record, setRecord] = useField<{ row: Habit; day: string } | undefined>("record", undefined);
  const [retry, setRetry] = useField<{ day: string; create: boolean } | undefined>("retry", undefined);
  const [message, setMessage] = useState("");
  const [ask, setAsk] = useField("ask", "");
  const [issue, setIssue] = useState("");
  const [deferred, setDeferred] = useField("deferred", "");
  const { data, submit, busy, warning, error } = useRoutine<State>(
    "/habits",
    "?" +
      [week && "week=" + week, month && "month=" + month]
        .filter(Boolean)
        .join("&"),
    30000,
  );
  const { editing, edit: setEditing, continueEditing, waiting } = useToolEdit(data?.targets);
  if (!data) return warning || <p>正在读取计划…</p>;
  const {
    day: today,
    done: hits,
    due,
  } = data.week.days[data.week.days.length - 1];
  const first = data.days[0];
  const goals = data.targets.filter(
    (x) =>
      view === "manage" ||
      x.status !== "archived" ||
      (view === "grid" ? data.days : [today]).some((day) => day in x.cells),
  );
  const chosen = goals.find((x) => x.id === selected) || goals[0];
  const start = data.calendar[0],
    last = data.calendar[data.calendar.length - 1];
  const completed = data.calendar.filter(
    (d) => chosen && done(chosen, d),
  ).length;
  const planned = data.calendar.filter(
    (d) => chosen && d <= today && d in chosen.cells,
  ).length;
  function showMonth(row: Habit) {
    setSelected(row.id);
    calendar.current?.scrollIntoView({
      block: "nearest",
      behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches
        ? "instant"
        : "smooth",
    });
  }
  const controls = (
    <button className="primary" onClick={() => setEditing(null)}>
      <Icon name="plus" />
      新增目标
    </button>
  );
  async function journal(day: string, create: boolean) {
    setAsk("");
    if (deferred === day) setDeferred("");
    const ok = await submit({ day, create }, "/diary");
    if (ok) {
      setRetry(undefined);
      setMessage(day + " · 已写入日记");
    } else setRetry({ day, create });
  }
  async function check(row: Habit, day: string, hit: boolean, remark = "") {
    const submitted = form.atSubmit();
    const result = await submit({
      action: "check",
      ...identity(row),
      day,
      done: hit,
      remark,
    });
    if (!result) return;
    if (submitted.current()) {
      if (!submitted.changed()) setRecord(undefined);
      else if (record && row.cells[day] !== remark) {
        const cells = { ...row.cells, [day]: remark };
        setRecord((open) => open && { ...open, row: { ...row, cells, revision: row.revision + 1 } });
      }
    }
    setSelected(row.id);
    setMessage(day + " · " + row.title + (hit ? " 已打卡" : " 已撤销"));
    if (result.diary === "ask") setAsk(day);
    if (result.diary === "write") await journal(day, false);
  }
  function cell(row: Habit, day: string, index: number) {
    const hit = done(row, day),
      future = day > today,
      planned = day in row.cells;
    const status = future
      ? "未来"
      : !planned
        ? "未计划"
        : hit
          ? "已完成"
          : "待完成";
    const label = title(row) + " " + day + " " + status;
    return (
      <button
        key={day}
        className={"rt-cell" + (day === today ? " rt-today" : "")}
        aria-label={label}
        aria-pressed={hit}
        title={label + (row.cells[day] ? " · " + row.cells[day] : "")}
        disabled={busy || future || !planned}
        onClick={() => void check(row, day, !hit)}
      >
        <small>
          {weekdays[index]} {+day.slice(-2)}
        </small>
        <span>
          {future ? "…" : !planned ? "—" : hit ? <Icon name="check" /> : "○"}
        </span>
      </button>
    );
  }
  const summary = (
    <div className="rt-card">
      <header className="rt-row">
        <h3>
          本周 · {data.week.days[0].day.slice(5)} 至{" "}
          {moveDay(data.week.days[0].day, 6).slice(5)}
        </h3>
      </header>
      <div className="rt-metrics">
        <div>
          <small>
            完成率 · {data.week.done}/{data.week.due}
          </small>
          <strong>{percent(data.week.done, data.week.due)}</strong>
        </div>
        <div>
          <small>最长连续</small>
          <strong>
            {data.targets.reduce((m, r) => Math.max(m, r.longest), 0)} 次
          </strong>
        </div>
        <div>
          <small>全勤</small>
          <strong>{data.week.full_days} 天</strong>
        </div>
      </div>
    </div>
  );
  return (
    <section className="rt">
      <header className="rt-row">
        <h2>
          习惯打卡{" "}
          {due > 0 && (
            <small>
              今天 {hits}/{due}
            </small>
          )}
        </h2>
        {controls}
      </header>
      {data.targets.length > 0 && (
        <div className="rt-row rt-habit-bar">
          <div className="rt-row rt-tabs">
            {(["grid", "list", "manage"] as const).map((v, i) => (
              <button
                key={v}
                aria-pressed={view === v}
                onClick={() => setView(v)}
              >
                {["周历", "今天", "管理"][i]}
              </button>
            ))}
          </div>
          <label>
            {fixedSelect(
              {
                off: "不写日记",
                existing: "仅写已有日记",
                ask: "缺日记时询问",
              },
              data.period ? data.diary : "off",
              (next) => submit({ action: "settings", diary: next }),
              { "aria-label": "写入日记", disabled: !data.period || busy },
            )}
          </label>
          {!data.period && <small>开启周期笔记后可用</small>}
        </div>
      )}
      {warning}
      {deferred && data.diary === "ask" && data.period && !ask && (
        <div className="rt-row">
          <small>{deferred} 的打卡已单独保存</small>
          <button className="rt-plain" onClick={() => setAsk(deferred)}>
            补写日记
          </button>
        </div>
      )}
      {retry && (
        <div className="rt-row" role="alert">
          打卡变更已保存，{retry.day} 日记未写入。
          {plainButton("仅重试写入", () => journal(retry.day, retry.create))}
        </div>
      )}
      <span aria-live="polite" className="visually-hidden">
        {message}
      </span>
      <div className={view === "grid" && chosen ? "rt-grid-layout" : ""}>
        <div>
          {view === "grid" && goals.length > 0 && (
            <div className="rt-row rt-week">
              <button
                aria-label="上一周"
                onClick={() => setWeek(moveDay(first, -7))}
              >
                <Icon name="chevron-left" />
              </button>
              <strong>
                {first.slice(5)} — {data.days[6].slice(5)}
              </strong>
              <button
                aria-label="下一周"
                disabled={data.days[6] >= today}
                onClick={() => setWeek(moveDay(first, 7))}
              >
                <Icon name="chevron-right" />
              </button>
              {data.days[6] < today && (
                plainButton("回到本周", () => setWeek(""))
              )}
            </div>
          )}
          {!goals.length && (
            <div className="rt-card">
              <h3>还没有打卡目标</h3>
              <small>添加一个小目标，选好每周计划日，就可以在这里打卡。</small>
            </div>
          )}
          {goals.map((row, index) => (
            <div
              key={row.id}
              className={
                "rt-card rt-goal" +
                (chosen === row && view === "grid" ? " selected" : "")
              }
            >
              <div className="rt-row">
                <div className="rt-goal-title">
                  <button
                    className="rt-plain"
                    title={view === "grid" ? "查看月历" : "编辑目标"}
                    aria-label={
                      (view === "grid" ? "查看月历 · " : "编辑目标 · ") +
                      row.title
                    }
                    onClick={() =>
                      view === "grid" ? showMonth(row) : setEditing(row)
                    }
                  >
                    {title(row)} {view === "grid" && <Icon name="calendar" />}
                  </button>
                  <small>
                    {row.status !== "active" || view === "manage"
                      ? labels[row.status] + " · "
                      : ""}
                    连续 {row.current} 次 · 最长 {row.longest} 次
                  </small>
                </div>
                {view === "list" && (
                  <button
                    className={done(row, today) ? "secondary" : "primary"}
                    disabled={busy || !(today in row.cells)}
                    onClick={() => check(row, today, !done(row, today))}
                  >
                    {done(row, today)
                      ? "✓ 已完成"
                      : today in row.cells
                        ? "打卡"
                        : "未计划"}
                  </button>
                )}
                {view !== "manage" && (
                  <button
                    className="rt-plain"
                    disabled={
                      !(view === "grid" ? data.days : [today]).some(
                        (d) => d <= today && d in row.cells,
                      )
                    }
                    onClick={() => {
                      const days = (
                        view === "grid" ? data.days : [today]
                      ).filter((d) => d <= today && d in row.cells);
                      setRecord({ row, day: days[days.length - 1] });
                    }}
                  >
                    备注
                  </button>
                )}
                <button
                  className="rt-plain"
                  aria-label={"编辑 " + row.title}
                  onClick={() => setEditing(row)}
                >
                  <Icon name="edit" />
                </button>
              </div>
              {view === "grid" && (
                <div className="rt-grid">
                  {data.days.map((day, i) => cell(row, day, i))}
                </div>
              )}
              {view === "list" && row.cells[today] && <p>{row.cells[today]}</p>}
              {view === "manage" && (
                <>
                  <small>
                    {row.start_day} 起 · 每周
                    {row.rule.weekdays.map((i) => weekdays[i]).join("、")}
                    {row.rule.from > today
                      ? "（" + row.rule.from + " 生效）"
                      : ""}
                    {row.remark && " · " + row.remark}
                  </small>
                  <div className="rt-row rt-manage">
                    {[
                      "up",
                      "down",
                      row.status === "active" ? "pause" : "resume",
                      row.status === "archived" ? "purge" : "archive",
                    ].map((action) => (
                      <button
                        key={action}
                        disabled={
                          busy ||
                          (action === "up" && !index) ||
                          (action === "down" && index === goals.length - 1)
                        }
                        onClick={async () => {
                          const impact = row.impact;
                          if (
                            action === "purge" &&
                            impact &&
                            !(await askConfirm({
                              title: "永久清除",
                              message:
                                "「" +
                                row.title +
                                "」的 " +
                                impact.count +
                                " 天打卡和全部计划将被永久清除，无法恢复。",
                              detail: impact.dates.length
                                ? [
                                    "已写入的 " +
                                      impact.dates.length +
                                      " 篇日记保留为普通文字：" +
                                      impact.dates.slice(0, 8).join("、") +
                                      (impact.dates.length > 8 ? " 等" : ""),
                                  ]
                                : undefined,
                              confirm: "永久清除",
                              danger: true,
                            }))
                          )
                            return;
                          await submit({
                            action,
                            ...identity(row),
                            preview: impact?.preview,
                          });
                        }}
                      >
                        {
                          (
                            {
                              up: "上移",
                              down: "下移",
                              pause: "暂停",
                              resume: "恢复",
                              archive: "归档",
                              purge: "永久清除",
                            } as Record<string, string>
                          )[action]
                        }
                      </button>
                    ))}
                  </div>
                </>
              )}
            </div>
          ))}
          {view === "grid" && goals.length > 0 && (
            <small>○ 待完成　✓ 已完成　— 未计划　… 未来</small>
          )}
          {goals.length > 0 && summary}
        </div>
        {view === "grid" && chosen && (
          <aside className="rt-card rt-month" ref={calendar}>
            <header className="rt-row">
              <button
                aria-label="上一月"
                onClick={() => setMonth(moveDay(start, -1))}
              >
                <Icon name="chevron-left" />
              </button>
              <h3>{start.slice(0, 7)}</h3>
              <button
                aria-label="下一月"
                disabled={last >= today}
                onClick={() => setMonth(moveDay(last, 1))}
              >
                <Icon name="chevron-right" />
              </button>
            </header>
            <strong>
              {title(chosen)} · {completed}/{planned}
            </strong>
            <div className="rt-grid">
              {weekdays.map((x) => (
                <small key={x}>{x}</small>
              ))}
              {data.calendar.map((day, i) => (
                <span
                  key={day}
                  className={
                    done(chosen, day)
                      ? "hit"
                      : day in chosen.cells && day <= today
                        ? "pending"
                        : ""
                  }
                  style={
                    !i
                      ? {
                          gridColumnStart: mondayIndex(new Date(start)) + 1,
                        }
                      : undefined
                  }
                  title={day + (done(chosen, day) ? " 已完成" : "")}
                >
                  {+day.slice(-2)}
                </span>
              ))}
            </div>
          </aside>
        )}
      </div>
      {editing !== undefined && (
        <Modal
          title={editing ? "编辑目标" : "新增目标"}
          onClose={() => { operation.clear(); setEditing(undefined); }}
        >
          <form
            ref={form.ref}
            className="rt rt-form"
            onSubmit={formSubmit(async (e) => {
              if (waiting) return setIssue("目标已变化，请核对后再试。");
              const source = e.currentTarget;
              const fields = new FormData(source);
              const days = fields.getAll("weekday").map(Number);
              if (!days.length) return setIssue("请至少选择一个计划日。");
              setIssue("");
              const values = {
                action: editing ? "edit" : "create",
                ...(editing ? identity(editing) : {}),
                title: fields.get("title"),
                icon: fields.get("icon"),
                remark: fields.get("remark"),
                area_id: fields.has("area")
                  ? fields.get("area") || null
                  : editing?.area_id,
                start_day: fields.get("start"),
                end_day: fields.get("end") || null,
                day: fields.get("from") || null,
                weekdays: days,
              };
              const submitted = form.atSubmit();
              const result = await submit({ ...values, operation_id: operation.id(values) });
              if (result) {
                operation.clear();
                if (submitted.current()) {
                  if (!submitted.changed()) setEditing(undefined);
                  // A different start date needs its own goal. Existing starts are immutable.
                  else if (editing || fields.get("start") === new FormData(source).get("start"))
                    continueEditing(editing?.id ?? result.id);
                }
                if (result.id) {
                  setWeek("");
                  setSelected(result.id);
                }
              }
            })}
          >
            {formInput("目标名称", "title", {
              required: true,
              maxLength: 128,
              autoFocus: true,
              defaultValue: editing?.title,
              placeholder: "如 阅读 20 分钟",
            })}
            <div className="rt-row">
              {formInput("开始日", "start", {
                required: true,
                type: "date",
                readOnly: !!editing,
                min: "1900-01-01",
                defaultValue: editing?.start_day || today,
              })}
              {formInput("结束日（选填）", "end", {
                type: "date",
                defaultValue: editing?.end_day || "",
              })}
            </div>
            <fieldset>
              <legend>每周计划日</legend>
              <div className="rt-grid">
                {weekdays.map((x, i) => (
                  <label key={x}>
                    <input
                      type="checkbox"
                      name="weekday"
                      value={i}
                      defaultChecked={
                        editing ? editing.rule.weekdays.includes(i) : true
                      }
                    />
                    {x}
                  </label>
                ))}
              </div>
            </fieldset>
            {editing && (
              formInput("调整频率从此日生效", "from", {
                type: "date",
                min: moveDay(today, 1),
                defaultValue:
                  editing.rule.from > today
                    ? editing.rule.from
                    : moveDay(today, 1),
              })
            )}
            <div className="rt-row">
              {formInput("图标", "icon", {
                maxLength: 12,
                placeholder: "如 🌱",
                defaultValue: editing?.icon,
              })}
              {data.areas && (
                <label>
                  领域
                  <select name="area" defaultValue={editing?.area_id || ""}>
                    <option value="">无关联</option>
                    {editing?.area_id &&
                      !data.areas.some((a) => a.id === editing.area_id) && (
                        <option value={editing.area_id}>保留原关联</option>
                      )}
                    {data.areas.map((a) => (
                      <option value={a.id} key={a.id}>
                        {a.title}
                      </option>
                    ))}
                  </select>
                </label>
              )}
            </div>
            {formInput("目标备注", "remark", {
              maxLength: 512,
              defaultValue: editing?.remark,
            })}
            {issue && <span role="alert">{issue}</span>}
            {error && <span role="alert">{error}</span>}
            <button className="primary" disabled={busy}>
              {editing ? "保存修改" : "创建目标"}
            </button>
          </form>
        </Modal>
      )}
      {record && (
        <Modal
          title={record.row.title + " · 打卡备注"}
          onClose={() => setRecord(undefined)}
        >
          <form
            ref={form.ref}
            className="rt rt-form"
            onSubmit={formSubmit((e) => {
              void check(
                record.row,
                record.day,
                true,
                String(new FormData(e.currentTarget).get("note")),
              );
            })}
          >
            <label>
              计划日期
              <select
                value={record.day}
                onChange={(e) => setRecord({ ...record, day: e.target.value })}
              >
                {(view === "grid" ? data.days : [today])
                  .filter((day) => day <= today && day in record.row.cells)
                  .map(textOption)}
              </select>
            </label>
            <label>
              备注
              <input
                name="note"
                key={record.day}
                defaultValue={record.row.cells[record.day] || ""}
                maxLength={512}
              />
            </label>
            {error && <span role="alert">{error}</span>}
            <button className="primary" disabled={busy}>
              {done(record.row, record.day) ? "保存备注" : "打卡并保存"}
            </button>
          </form>
        </Modal>
      )}
      {ask && (
        <Modal
          title="打卡变更已保存"
          onClose={() => {
            setDeferred(ask);
            setAsk("");
          }}
        >
          <p>{ask} 还没有日记。要为这一天创建日记并写入打卡记录吗？</p>
          <div className="rt-row">
            {secondaryButton("只保存打卡", () => {
              setDeferred(ask);
              setAsk("");
            })}
            {primaryButton("创建日记并写入", () => journal(ask, true))}
          </div>
        </Modal>
      )}
    </section>
  );
}

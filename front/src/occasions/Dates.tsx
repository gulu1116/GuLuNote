import { ask } from "../lib/confirm";
import { useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api, write } from "../data/session";
import { expected, scope, type Proof } from "../captures/client";
import { uid } from "../data/types";
import { useLibrary } from "../data/context";
import { Modal, Icon } from "../components/Primitives";
import "./tools.css";

type Values = {
  title: string;
  target_date: string;
  mode: "until" | "since";
  recurrence: "once" | "yearly" | "leap_only";
};
type Row = Proof &
  Values & {
    day: string;
    days: number;
    elapsed: number;
    pinned: boolean;
    state: string;
    entries: {
      id: string;
      day: string;
      moved: boolean;
      can_sync: boolean;
      trashed: boolean;
    }[];
  };
type Board = {
  items: Row[];
  today: string;
  reminders: boolean;
  timezone: string;
  as_of: string;
};

function nextDay(v: Values, today: string) {
  const day = v.target_date;
  if (!day || v.recurrence === "once" || day >= today) return day;
  for (let year = +today.slice(0, 4); year < 9999; year++) {
    let next = year + day.slice(4);
    if (
      next.endsWith("02-29") &&
      new Date(next + "T00:00Z").getUTCMonth() !== 1
    ) {
      if (v.recurrence === "leap_only") continue;
      next = year + "-02-28";
    }
    if (next >= today) return next;
  }
  return "";
}
function label(row: Row) {
  const delta = row.mode === "since" ? -row.elapsed : row.days;
  if (!delta) return "今天";
  return delta > 0
    ? "还有 " + delta + " 天"
    : (row.mode === "since" ? "已过 " : "过去 ") + Math.abs(delta) + " 天";
}
function before(day: string, n: number) {
  return new Date(Date.parse(day + "T00:00Z") - n * 86400000)
    .toISOString()
    .slice(0, 10);
}
const entryUrl = (r: Row["entries"][number]) =>
  r.trashed ? "/trash" : "/planner?task=" + r.id;
const values = (r: Values): Values => ({
  title: r.title,
  mode: r.mode,
  target_date: r.target_date,
  recurrence: r.recurrence,
});

export default function Dates() {
  const [params] = useSearchParams();
  const [b, set] = useState<Board>(),
    [error, fail] = useState(""),
    [filter, show] = useState("active");
  const [editing, edit] = useState<Row | null>(),
    [draft, change] = useState<Values>();
  const [schedule, plan] = useState<Row>(),
    [sync, move] = useState(false);
  const [offsets, choose] = useState<number[]>([]),
    [clock, time] = useState("09:00"),
    [busy, lock] = useState(false);
  const { reload, notify } = useLibrary();
  const retry = useRef({ key: "", op: "" });
  async function refresh() {
    try {
      const data = await api<Board>("/occasions");
      set(data);
      fail("");
    } catch {
      fail("暂时无法读取纪念日，请检查网络或功能设置。");
    }
  }
  useEffect(() => {
    void refresh();
  }, []);
  function close() {
    edit(undefined);
    plan(undefined);
    fail("");
    move(false);
    choose([]);
    time("09:00");
  }
  async function save(path: string, body: object, method = "POST") {
    if (busy) return;
    const key = JSON.stringify([path, method, body]);
    if (retry.current.key !== key) retry.current = { key, op: uid() };
    lock(true);
    fail("");
    try {
      const result = await write(
        "/occasions" + path,
        { ...body, operation_id: retry.current.op },
        method,
      );
      retry.current.key = "";
      close();
      if (result.task_id) {
        notify(
          "已加入日程" + (result.skipped?.length ? "，已跳过过期提醒" : ""),
        );
        void reload();
      }
      await refresh();
    } catch (e) {
      const code = (e as { code?: string }).code;
      fail(
        code === "SCHEDULE_CHANGED"
          ? "日程已被修改。取消同步可仅更新纪念日。"
          : code === "REMINDER_PAST"
            ? "改期后有提醒已过，请先调整日程提醒。"
            : code === "REVISION_CONFLICT"
              ? "记录有变化，请关闭后刷新再试。"
              : "请检查名称、日期和功能权限，网络异常可重试。",
      );
    } finally {
      lock(false);
    }
  }
  function update(r: Row, patch: Partial<Row>, sync = false) {
    return save(
      "/" + r.id,
      {
        ...expected(r),
        ...values(r),
        pinned: r.pinned,
        state: r.state,
        ...patch,
        sync,
      },
      "PATCH",
    );
  }
  const alert = error && (
    <p role="alert">
      {error}{" "}
      <button
        type="button"
        className="text-button"
        onClick={() => void refresh()}
      >
        刷新
      </button>
    </p>
  );
  if (!b) return alert || <p>正在读取纪念日…</p>;
  const selected = b.items
    .filter((x) => x.state === filter)
    .sort(
      (x, y) =>
        Number(y.pinned) - Number(x.pinned) ||
        Math.abs(x.days) - Math.abs(y.days),
    );
  const next = draft && nextDay(draft, b.today);
  const hour = new Intl.DateTimeFormat("en-GB", {
    timeZone: b.timezone,
    hourCycle: "h23",
    hour: "2-digit",
    minute: "2-digit",
  }).format(new Date(b.as_of));
  const groups = ["今天", "即将到来", "已过去"];
  return (
    <section className="occasion-tool oc-dates">
      <div className="oc-flex">
        <h2>重要日子</h2>
        <button
          className="primary"
          onClick={() => {
            change({
              title: "",
              target_date: b.today,
              mode: "until",
              recurrence: "once",
            });
            edit(null);
          }}
        >
          <Icon name="plus" /> 新增日期
        </button>
      </div>
      <div className="oc-switch">
        {Object.entries({
          active: "全部",
          archived: "已归档",
          trash: "已回收",
        }).map(([state, title]) => (
          <button
            key={state}
            aria-pressed={filter === state}
            onClick={() => show(state)}
          >
            {title}
          </button>
        ))}
      </div>
      {editing === undefined && !schedule && alert}
      {!selected.length && (
        <p className="oc-muted">
          {filter === "active"
            ? "生日、旅行、重要截止日，都可以记在这里。"
            : "暂无记录"}
        </p>
      )}
      {groups.map((title, i) => {
        const rows = selected.filter((x) =>
          i === 0 ? x.days === 0 : i === 1 ? x.days > 0 : x.days < 0,
        );
        return (
          rows.length > 0 && (
            <div key={title}>
              <h3>{title}</h3>
              {rows.map((r) => {
                const current = r.entries.find((e) => e.day === r.day);
                return (
                  <details
                    className="oc-card"
                    key={r.id}
                    open={params.get("item") === r.id || undefined}
                  >
                    <summary>
                      <span>
                        {r.pinned && "★ "}
                        {r.title}
                        <small>
                          {r.day}
                          {r.recurrence !== "once" ? " · 每年" : ""}
                        </small>
                      </span>
                      <strong>{label(r)}</strong>
                    </summary>
                    {r.entries.map((e) => (
                      <div className="oc-flex" key={e.id}>
                        <span>
                          {e.day}
                          {e.moved ? " · 日程已单独改期" : ""}
                        </span>
                        <Link to={entryUrl(e)}>
                          {e.trashed ? "去回收站恢复" : "查看日程"}
                        </Link>
                      </div>
                    ))}
                    <div className="oc-flex oc-date-actions">
                      {filter === "active" ? (
                        <>
                          {!current && (
                            <button
                              className="secondary"
                              onClick={() => plan(r)}
                            >
                              加入日程
                            </button>
                          )}
                          <button
                            className="text-button"
                            onClick={() => {
                              change(values(r));
                              edit(r);
                            }}
                          >
                            编辑
                          </button>
                          <button
                            className="text-button"
                            onClick={() => update(r, { pinned: !r.pinned })}
                          >
                            {r.pinned ? "取消置顶" : "置顶"}
                          </button>
                          <button
                            className="text-button"
                            onClick={() => update(r, { state: "archived" })}
                          >
                            归档
                          </button>
                        </>
                      ) : (
                        <button
                          className="secondary"
                          onClick={() => update(r, { state: "active" })}
                        >
                          恢复
                        </button>
                      )}
                      {filter !== "trash" && (
                        <button
                          className="text-button"
                          onClick={async () => {
                            if (
                              await ask({
                                title: "移入回收区",
                                message: "已创建的日程和提醒将保留。",
                                confirm: "移入回收区",
                                danger: true,
                              })
                            )
                              void update(r, { state: "trash" });
                          }}
                        >
                          回收
                        </button>
                      )}
                    </div>
                  </details>
                );
              })}
            </div>
          )
        );
      })}
      {draft && editing !== undefined && (
        <Modal
          title={editing ? "编辑纪念日" : "记一个重要日子"}
          onClose={close}
        >
          <form
            className="occasion-tool oc-form"
            onSubmit={(e) => {
              e.preventDefault();
              void (editing
                ? update(editing, draft, sync)
                : save("", { ...scope(), ...draft }));
            }}
          >
            <label>
              名称
              <input
                required
                maxLength={512}
                value={draft.title}
                onChange={(e) => change({ ...draft, title: e.target.value })}
                placeholder="例如，毕业旅行"
              />
            </label>
            {b.items.some(
              (r) =>
                r.id !== editing?.id &&
                draft.title.trim() &&
                r.title === draft.title.trim(),
            ) && <small>已存在同名记录，可以继续创建。</small>}
            <div className="oc-flex">
              <label>
                显示
                <select
                  value={draft.mode}
                  onChange={(e) =>
                    change({ ...draft, mode: e.target.value as Values["mode"] })
                  }
                >
                  <option value="until">距离某日</option>
                  <option value="since">自某日起</option>
                </select>
              </label>
              <label>
                目标日
                <input
                  type="date"
                  min="1000-01-01"
                  max="9998-12-31"
                  required
                  value={draft.target_date}
                  onChange={(e) => {
                    move(false);
                    change({ ...draft, target_date: e.target.value });
                  }}
                />
              </label>
            </div>
            <label>
              重复
              <select
                value={draft.recurrence}
                onChange={(e) => {
                  move(false);
                  change({
                    ...draft,
                    recurrence: e.target.value as Values["recurrence"],
                  });
                }}
              >
                <option value="once">不重复</option>
                <option value="yearly">
                  {draft.target_date.endsWith("02-29")
                    ? "每年 · 平年按 2 月 28 日"
                    : "每年"}
                </option>
                {draft.target_date.endsWith("02-29") && (
                  <option value="leap_only">仅闰年</option>
                )}
              </select>
            </label>
            {draft.recurrence !== "once" && next && (
              <small>下一次 · {next}</small>
            )}
            {editing &&
              next &&
              editing.day !== next &&
              editing.entries
                .filter((e) => e.day === editing.day)
                .map((e) =>
                  e.can_sync &&
                  next >= b.today &&
                  !editing.entries.some((x) => x.day === next) ? (
                    <label key={e.id}>
                      <input
                        type="checkbox"
                        checked={sync}
                        onChange={(ev) => move(ev.target.checked)}
                      />{" "}
                      同步改期 {editing.day} 的日程
                    </label>
                  ) : (
                    <small key={e.id}>原日程将保留，不会自动改期。</small>
                  ),
                )}
            {alert}
            <button className="primary" disabled={busy || !draft.title.trim()}>
              保存
            </button>
          </form>
        </Modal>
      )}
      {schedule && (
        <Modal title="加入日程" onClose={close}>
          <form
            className="occasion-tool oc-form"
            onSubmit={(e) => {
              e.preventDefault();
              void save("/" + schedule.id + "/schedule", {
                ...expected(schedule),
                day: schedule.day,
                offsets,
                clock,
              });
            }}
          >
            <strong>
              {schedule.title} · {schedule.day}
            </strong>
            {schedule.day < b.today ? (
              <small>日期已过，仅创建日程。</small>
            ) : b.reminders ? (
              <>
                <label>
                  提醒时间
                  <input
                    type="time"
                    required
                    value={clock}
                    onChange={(e) => {
                      const next = e.target.value;
                      time(next);
                      if (next && next <= hour)
                        choose(
                          offsets.filter(
                            (n) => before(schedule.day, n) !== b.today,
                          ),
                        );
                    }}
                  />
                </label>
                <small>勾选日期后提醒 · {b.timezone}</small>
                {[0, 1, 2, 3, 7].map((n) => {
                  const day = before(schedule.day, n);
                  if (day < b.today) return null;
                  const missed = day === b.today && clock <= hour;
                  return (
                    <label key={n}>
                      <input
                        type="checkbox"
                        checked={offsets.includes(n)}
                        disabled={missed}
                        onChange={(e) =>
                          choose(
                            e.target.checked
                              ? [...offsets, n]
                              : offsets.filter((x) => x !== n),
                          )
                        }
                      />{" "}
                      {n ? "提前 " + n + " 天" : "当天"} ·{" "}
                      {missed ? "请选择稍晚时间" : day}
                    </label>
                  );
                })}
              </>
            ) : (
              <small>提醒已停用，仅创建日程。</small>
            )}
            {alert}
            <button className="primary" disabled={busy}>
              确认创建日程
            </button>
          </form>
        </Modal>
      )}
    </section>
  );
}

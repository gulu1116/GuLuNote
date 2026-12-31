import { useField, useToolForm, useToolLink } from "../hooks/tool-draft";
import { observeAfter } from "../lib/observe";
import {
  primaryButton,
  secondaryButton,
  plainButton,
} from "../components/buttons";
import {
  formInput,
  formSubmit,
  bindValue,
  checkbox,
} from "../components/options";
import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { api, libraryScope } from "../data/session";
import { Icon, Modal } from "../components/Primitives";
import { inZone, offsets } from "../lib/task-time";
import { type Clock, useRoutine, percent } from "./shared";
import { ask } from "../lib/confirm";

type Target = { kind: "task" | "note" | "project"; title: string; id: string };
type Session = {
  id: string;
  revision: number;
  minutes: number;
  elapsed: number;
  target: Target | null;
  status: "paused" | "running" | "completed";
};
type Detail = {
  id: string;
  revision: number;
  start: string;
  end: string;
  status: string;
  target: Target;
  seconds: number;
  total: number;
  remark: string;
};
type Day = { day: string; seconds: number; completed: number; stopped: number };
type Summary = Day & {
  starts: number;
  days: Day[];
  hours: number[];
  items: Detail[];
};
type State = Clock & {
  active: Session | null;
  details: Summary;
  week: Summary;
};
const types = { task: "任务", project: "项目", note: "笔记" };
const duration = (seconds: number) =>
  seconds > 0 && seconds < 60
    ? "不足 1 分钟"
    : Math.floor(seconds / 60) + " 分钟";
const time = (s: number) =>
  [Math.floor(s / 60), s % 60].map((v) => String(v).padStart(2, "0")).join(":");
const key = () => libraryScope() + ".focus.";
function shiftTime(value: string, original: string, zone: string) {
  if (value === inZone(original, zone).slice(0, 16)) return original;
  return offsets(value, zone)[0];
}

function Picker({
  pick,
  close,
}: {
  pick: (item: Target | null) => void;
  close: () => void;
}) {
  const [query, setQuery] = useState("");
  const [items, setItems] = useState<Target[]>();
  const [error, setError] = useState("");
  useEffect(() => {
    return observeAfter(
      query ? 150 : 0,
      (signal) => api<Target[]>("/focus/targets?q=" + encodeURIComponent(query), { signal }),
      (next) => {
        setError("");
        setItems(next);
      },
      (e) => setError(e.message),
    );
  }, [query]);
  return (
    <Modal title="选择专注对象" onClose={close}>
      <input
        className="form-input"
        autoFocus
        type="search"
        aria-label="搜索专注对象"
        placeholder="搜索任务、笔记、项目"
        value={query}
        maxLength={512}
        onChange={(e) => setQuery(e.target.value)}
      />
      <div className="rt rt-options">
        {plainButton("纯专注 · 不绑定", () => pick(null))}
        {error ||
          items?.map((x) => (
            <button key={x.kind + x.id} onClick={() => pick(x)}>
              <small>{types[x.kind]}</small> {x.title || "未命名"}
            </button>
          ))}
        {items && !items.length && <small>没有匹配的对象</small>}
      </div>
    </Modal>
  );
}

async function bell(prefix: string) {
  const custom = localStorage.getItem(prefix + "sound");
  if (custom) return new Audio(custom).play();
  const ctx = new AudioContext(),
    osc = ctx.createOscillator(),
    gain = ctx.createGain();
  osc.frequency.value = 660;
  gain.gain.setValueAtTime(0.18, ctx.currentTime);
  gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.9);
  osc.connect(gain).connect(ctx.destination);
  osc.start();
  osc.stop(ctx.currentTime + 1);
  osc.onended = () => void ctx.close();
  return ctx.resume();
}

export default function Focus() {
  const [params] = useSearchParams();
  const form = useToolForm();
  const [day, setDay] = useField("day", "");
  const { data, submit, busy, error, warning, disconnected, reload } =
    useRoutine<State>("/focus", day ? "?day=" + day : "", 5000);
  const prefix = key();
  const changes = useRef({ sound: 0, notify: 0 });
  const [minutes, setMinutes] = useState(
    () => localStorage.getItem(prefix + "minutes") || "25",
  );
  const [target, setTarget] = useField<Target | null>("target", null);
  const link = useToolLink(params);
  const [pickedFor, rememberPick] = useField<URLSearchParams | null>("pickedFor", null);
  const linkedTarget = useRef<AbortController | null>(null);
  const [picker, setPicker] = useState(false);
  const [settings, setSettings] = useField("settings", false);
  const [edit, setEdit] = useField<Detail | undefined>("edit", undefined);
  const [notice, setNotice] = useState("");
  // 计时设置和更正记录面板内的校验提示，切换面板时清空。
  const [issue, setIssue] = useState("");
  useEffect(() => setIssue(""), [settings, edit]);
  const [rest, setRest] = useField("rest",
    () => Number(localStorage.getItem(prefix + "rest")) || 5,
  );
  const [restUntil, setRestUntil] = useField("restUntil", 0);
  const [beep, setBeep] = useState(
    () => localStorage.getItem(prefix + "beep") === "on",
  );
  const [sound, setSound] = useState(
    () => !!localStorage.getItem(prefix + "sound"),
  );
  const [notify, setNotify] = useState(
    () => localStorage.getItem(prefix + "notify") === "on",
  );
  const [tick, setTick] = useState(performance.now());
  const last = useRef("");
  const active = data?.active;
  const paused = active?.status === "paused";
  useEffect(() => {
    const update = (event: StorageEvent) => {
      if (event.key === prefix + "minutes" && event.newValue)
        setMinutes(event.newValue);
    };
    window.addEventListener("storage", update);
    return () => {
      ++changes.current.notify;
      ++changes.current.sound;
      window.removeEventListener("storage", update);
    };
  }, [prefix]);
  const valid = Number.isInteger(+minutes) && +minutes >= 5 && +minutes <= 180;
  const total = active ? active.minutes * 60 : valid ? +minutes * 60 : 0;
  const restSeconds = Math.max(0, Math.ceil((restUntil - Date.now()) / 1000));
  const remaining =
    active && data
      ? Math.max(
          0,
          total -
            active.elapsed -
            (paused
              ? 0
              : Math.max(0, Math.floor((tick - data.received) / 1000))),
        )
      : restSeconds || total;
  const binding = active ? active.target : target;
  useEffect(() => {
    if (!active && !restUntil) return;
    const timer = window.setInterval(() => setTick(performance.now()), 300);
    return () => clearInterval(timer);
  }, [active?.id, restUntil]);
  useEffect(() => {
    if (restUntil && !restSeconds) {
      setRestUntil(0);
      setNotice("休息结束，可以开始下一轮。");
    }
  }, [restUntil, restSeconds]);
  useEffect(() => {
    if (!link || pickedFor === link) return;
    const kind = Object.keys(types).find((k) => link.has(k));
    if (!kind) return;
    const abort = new AbortController();
    linkedTarget.current = abort;
    api<Target[]>(
      "/focus/targets?target_id=" + encodeURIComponent(link.get(kind)!),
      { signal: abort.signal },
    )
      .then((items) => {
        if (abort.signal.aborted) return;
        const next = items.find((x) => x.kind === kind);
        if (next) setTarget(next);
        else setNotice("绑定对象不可用，可选择其他对象或纯专注。");
      })
      .catch((e) => {
        if (!abort.signal.aborted) setNotice(e.message);
      });
    return () => abort.abort();
  }, [link, pickedFor]);
  useEffect(() => {
    if (active?.status === "running" && !remaining) void reload();
    if (
      active?.status !== "completed" ||
      busy ||
      disconnected ||
      last.current === active.id
    )
      return;
    last.current = active.id;
    setNotice("本轮已完成，休息一下吧。");
    if (beep)
      void bell(prefix).catch(() => setNotice("本轮已完成，浏览器未能播放提示音。"));
    if (
      notify &&
      "Notification" in window &&
      Notification.permission === "granted"
    ) {
      try {
        new Notification("GuLuNote · 本轮专注已完成", { tag: active.id });
      } catch {
        /* 保留页内提示 */
      }
    }
    void submit({ action: "finish", id: active.id }).then((ok) => {
      if (!ok) setNotice("结束状态待确认，请刷新校准。");
    });
  }, [active?.id, active?.status, remaining, disconnected, busy]);
  function setDuration(v: string) {
    setMinutes(v);
    if (Number.isInteger(+v) && +v >= 5 && +v <= 180)
      localStorage.setItem(prefix + "minutes", v);
  }
  async function control(action: string) {
    if (
      action === "cancel" &&
      !(await ask({
        title: "放弃本轮",
        message: "本轮的时长和轮数都不会计入统计。",
        confirm: "放弃本轮",
        cancel: "继续专注",
        danger: true,
      }))
    )
      return;
    const ok = await submit(
      active
        ? { action, id: active.id, revision: active.revision }
        : {
            action,
            minutes: +minutes,
            kind: target?.kind,
            target_id: target?.id,
          },
    );
    if (ok) {
      setRestUntil(0);
      setNotice(
        action === "stop"
          ? "已提前结束，实际专注时长已保留。"
          : action === "cancel"
            ? "已放弃，本次不计统计。"
            : "",
      );
    }
  }
  if (!data) return warning || <p>正在校准时间…</p>;
  const { week, today, details, timezone } = data;
  const stats = week.days[week.days.length - 1];
  const disabled = busy || disconnected || active?.status === "completed";
  const compact = params.has("mini");
  const durationPicker = (
    <div
      className="rt-row rt-center rt-duration"
      role="group"
      aria-label="专注时长"
    >
      {[25, 45, 60].map((v) => (
        <button
          key={v}
          type="button"
          aria-pressed={+minutes === v}
          onClick={() => setDuration(String(v))}
        >
          {v} 分
        </button>
      ))}
      <label title="自定义分钟">
        <input
          onFocus={(e) => e.currentTarget.select()}
          aria-label="自定义分钟"
          type="number"
          value={minutes}
          min="5"
          max="180"
          onChange={(e) => setDuration(e.target.value)}
        />{" "}
        分
      </label>
      {!valid && <small>请输入 5–180 的整数</small>}
    </div>
  );
  return (
    <section className="rt rt-focus">
      {warning}
      <header className="rt-row">
        <h2>专注计时</h2>
        <div className="rt-row">
          {!compact && (
            <button
              className="rt-plain"
              onClick={() => {
                if (
                  !window.open(
                    "/tools/focus?mini=1",
                    "gulunote-focus",
                    "popup,width=440,height=680",
                  )
                )
                  setNotice("请允许本站打开小窗。");
              }}
            >
              小窗 ↗
            </button>
          )}
          <button className="rt-plain" onClick={() => setSettings(true)}>
            <Icon name="settings" /> 计时设置
          </button>
        </div>
      </header>
      <div className={compact ? "" : "rt-focus-layout"}>
        <div className="rt-card rt-timer">
          <div className="rt-ring">
            <svg viewBox="0 0 220 220" aria-hidden="true">
              <circle cx="110" cy="110" r="103" />
              <circle
                cx="110"
                cy="110"
                r="103"
                pathLength="100"
                strokeDasharray={
                  100 *
                    Math.min(
                      1,
                      remaining / (restSeconds ? rest * 60 : total || 1),
                    ) +
                  " 100"
                }
              />
            </svg>
            <small>
              {disconnected
                ? "离线估算"
                : paused
                  ? "已暂停"
                  : active
                    ? "专注中"
                    : restSeconds
                      ? "短休息"
                      : "准备专注"}
            </small>
            <strong role="timer">{time(remaining)}</strong>
            <small>
              {active
                ? active.minutes + " 分钟 · 本轮"
                : restSeconds
                  ? "放松片刻"
                  : ""}
            </small>
          </div>
          {active ? (
            <strong>{binding?.title || "纯专注"}</strong>
          ) : restSeconds ? null : (
            <>
              <button className="rt-plain" onClick={() => setPicker(true)}>
                {binding
                  ? types[binding.kind] + " · " + binding.title
                  : "关联任务、项目或笔记"}{" "}
                <Icon name="edit" />
              </button>
              {durationPicker}
            </>
          )}
          <div className="rt-row rt-center">
            {active ? (
              <>
                {primaryButton(
                  paused ? "继续" : "暂停",
                  () => control(paused ? "resume" : "pause"),
                  disabled,
                )}
                {secondaryButton("终止并保留", () => control("stop"), disabled)}
                <button
                  className="rt-plain"
                  disabled={disabled}
                  onClick={() => control("cancel")}
                >
                  放弃
                </button>
              </>
            ) : restSeconds ? (
              plainButton("结束休息", () => setRestUntil(0))
            ) : (
              <>
                {primaryButton(
                  "开始专注",
                  () => control("start"),
                  !valid || disabled,
                )}
                <button
                  disabled={rest < 1 || rest > 30 || !Number.isInteger(rest)}
                  onClick={() => {
                    setNotice("");
                    setRestUntil(Date.now() + rest * 60000);
                  }}
                >
                  休息 {rest} 分钟
                </button>
              </>
            )}
          </div>
          {notice && <small role="status">{notice}</small>}
        </div>
        {!compact && (
          <div className="rt-card">
            <header className="rt-row">
              <h3>本周概览</h3>
            </header>
            <div className="rt-metrics">
              {[
                ["今天", stats],
                ["本周", week],
              ].map(([title, values]) => {
                const v = values as Day;
                return (
                  <div key={String(title)}>
                    <small>
                      {String(title)} · 完成 {v.completed} 轮
                    </small>
                    <strong>{duration(v.seconds)}</strong>
                  </div>
                );
              })}
              <div>
                <small>完成率</small>
                <strong>{percent(week.completed, week.starts)}</strong>
              </div>
            </div>
            <div className="rt-trend">
              {week.days.map((d, i) => (
                <button
                  key={d.day}
                  title={d.day + " · " + duration(d.seconds)}
                  aria-label={d.day + " " + duration(d.seconds)}
                  aria-pressed={d.day === (day || today)}
                  onClick={() => setDay(d.day)}
                >
                  <span
                    style={{
                      height: Math.max(
                        3,
                        (65 * d.seconds) /
                          Math.max(1, ...week.days.map((x) => x.seconds)),
                      ),
                    }}
                  />
                  {"一二三四五六日"[i]}
                </button>
              ))}
              {Array.from({ length: 7 - week.days.length }, (_, i) => (
                <button key={i} disabled>
                  {"一二三四五六日"[i + week.days.length]}
                </button>
              ))}
            </div>
            {week.stopped > 0 && <small>提前结束 {week.stopped} 轮</small>}
            <header className="rt-row">
              <h3>开始时段</h3>
              <small>本周 · {timezone}</small>
            </header>
            {week.hours.some((n) => n > 0) ? (
              <>
                <div className="rt-hours">
                  {week.hours.map((n, i) => (
                    <span
                      key={i}
                      title={i + " 时 · " + n + " 轮"}
                      style={{
                        height: Math.max(
                          3,
                          (n * 36) / Math.max(...week.hours, 1),
                        ),
                      }}
                    />
                  ))}
                </div>
                <div className="rt-row">
                  <small>00:00</small>
                  <small>12:00</small>
                  <small>24:00</small>
                </div>
              </>
            ) : (
              <small>本周还没有专注记录。</small>
            )}
          </div>
        )}
      </div>
      {!compact && (
        <div className="rt-card">
          <header className="rt-row">
            <h3>每日明细</h3>
            <input
              aria-label="查看日期"
              type="date"
              max={today}
              {...bindValue(day || today, setDay)}
            />
          </header>
          {!details.items.length && <small>当天暂无已结束的专注记录。</small>}
          {details.items.map((item) => (
            <div className="rt-row rt-line" key={item.id}>
              <div>
                <strong>{item.target.title}</strong>
                <br />
                <small>
                  {inZone(item.start, timezone).slice(5, 16).replace("T", " ")}{" "}
                  – {inZone(item.end, timezone).slice(5, 16).replace("T", " ")}{" "}
                  · {item.status === "completed" ? "完成" : "提前结束"} ·{" "}
                  {duration(item.seconds)}
                  {item.seconds !== item.total && "（当日）"}
                </small>
                {item.remark && <p>{item.remark}</p>}
              </div>
              <button className="rt-plain" onClick={() => setEdit(item)}>
                更正
              </button>
            </div>
          ))}
        </div>
      )}
      {picker && (
        <Picker
          pick={(x) => {
            // 手动选择（包括纯专注）优先于还在加载的链接目标。
            linkedTarget.current?.abort();
            rememberPick(link);
            setTarget(x);
            setPicker(false);
          }}
          close={() => setPicker(false)}
        />
      )}
      {settings && (
        <Modal title="计时设置" onClose={() => setSettings(false)}>
          <div className="rt rt-form">
            <small>下轮专注时长 · 本机</small>
            {durationPicker}
            <label>
              短休息（1–30 分钟）
              <input
                type="number"
                min="1"
                max="30"
                value={rest || ""}
                onChange={(e) => setRest(+e.target.value)}
              />
            </label>
            <label>
              {checkbox(beep, (on) => {
                setBeep(on);
                localStorage.setItem(prefix + "beep", on ? "on" : "off");
              })}{" "}
              完成时播放提示音
            </label>
            <div className="rt-row">
              {plainButton(
                "试听",
                () =>
                  void bell(prefix)
                    .then(() => setIssue(""))
                    .catch(() => setIssue("无法播放，请尝试更换提示音。")),
              )}
              {sound && (
                plainButton("移除本地提示音", () => {
                  ++changes.current.sound;
                  localStorage.removeItem(prefix + "sound");
                  setSound(false);
                })
              )}
              <label>
                本地音频（最多 1 MB）
                <input
                  type="file"
                  accept="audio/*"
                  onChange={(e) => {
                    const file = e.target.files?.[0];
                    if (!file) return;
                    if (!file.type.startsWith("audio/") || file.size > 1048576)
                      return setIssue("请选择 1 MB 以内的音频。");
                    const version = ++changes.current.sound;
                    const reader = new FileReader();
                    reader.onload = () => {
                      if (prefix !== key() || version !== changes.current.sound) return;
                      try {
                        localStorage.setItem(
                          prefix + "sound",
                          String(reader.result),
                        );
                        setSound(true);
                        setIssue("");
                      } catch {
                        setIssue("设备空间不足，未替换提示音。");
                      }
                    };
                    reader.readAsDataURL(file);
                  }}
                />
              </label>
            </div>
            {issue && <span role="alert">{issue}</span>}
            {"Notification" in window && (
              <label>
                {checkbox(notify, async (checked) => {
                  const version = ++changes.current.notify;
                  const on = checked && (await Notification.requestPermission()) === "granted";
                  if (prefix !== key() || version !== changes.current.notify) return;
                  setNotify(on);
                  localStorage.setItem(prefix + "notify", on ? "on" : "off");
                })}{" "}
                完成时发送设备通知
              </label>
            )}
            <small>
              提示音和通知需要保留计时页或小窗。关闭小窗不会结束专注。
            </small>
            {primaryButton(
              "完成",
              () => {
                localStorage.setItem(prefix + "rest", String(rest));
                setSettings(false);
              },
              !valid || rest < 1 || rest > 30 || !Number.isInteger(rest),
            )}
          </div>
        </Modal>
      )}
      {edit && (
        <Modal title="更正记录" onClose={() => setEdit(undefined)}>
          <form
            ref={form.ref}
            className="rt rt-form"
            onSubmit={formSubmit(async (e) => {
              const submitted = form.atSubmit();
              const fields = new FormData(e.currentTarget),
                start = shiftTime(
                  String(fields.get("start")),
                  edit.start,
                  timezone,
                ),
                end = shiftTime(String(fields.get("end")), edit.end, timezone);
              if (!start || !end) return setIssue("请输入库时区内的有效时间。");
              const result = await submit({
                action: "correct",
                id: edit.id,
                revision: edit.revision,
                start,
                end,
                remark: fields.get("remark"),
              });
              if (result && submitted.current()) {
                setEdit(submitted.changed()
                  ? { ...edit, start, end, revision: edit.revision + 1, remark: String(fields.get("remark")) }
                  : undefined);
              }
            })}
          >
            <small>按 {timezone} 更正起止，保留原暂停区间。</small>
            {formInput("开始", "start", {
              type: "datetime-local",
              required: true,
              defaultValue: inZone(edit.start, timezone).slice(0, 16),
            })}
            {formInput("结束", "end", {
              type: "datetime-local",
              required: true,
              defaultValue: inZone(edit.end, timezone).slice(0, 16),
            })}
            {formInput("备注", "remark", {
              maxLength: 512,
              defaultValue: edit.remark,
            })}
            {issue && <span role="alert">{issue}</span>}
            {error && <span role="alert">{error}</span>}
            <button className="primary" disabled={busy}>
              保存更正
            </button>
          </form>
        </Modal>
      )}
    </section>
  );
}

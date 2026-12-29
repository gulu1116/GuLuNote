import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useLibrary } from "../data/context";
import { api, capabilities, libraryScope, write } from "../data/session";
import { readTask, sameScope } from "../data/tasks";
import { type ReminderRule, type Task, uid } from "../data/types";
import { inZone, offsets } from "../lib/task-time";
import { Modal } from "./Primitives";

type Target = Pick<Task, "startAt" | "endAt" | "reminders">;
const anchorText = { start: "计划开始", end: "截止日期", fixed: "指定时刻" };

function targetTime(rule: ReminderRule, target: Target, zone: string) {
  if (rule.anchor === "fixed") return rule.at;
  const boundary = rule.anchor === "start" ? target.startAt : target.endAt;
  if (!boundary) return;
  const moment =
    boundary.length === 10
      ? offsets(boundary + "T" + rule.clock, zone)[0]
      : boundary;
  if (
    !moment ||
    !Number.isFinite(Date.parse(moment)) ||
    Math.abs(rule.minutes) > 525600
  )
    return;
  return new Date(Date.parse(moment) + rule.minutes * 60000).toISOString();
}
export function reminderError(target: Target, zone: string) {
  if (!capabilities()?.reminders_enabled) return "";
  for (const rule of target.reminders ?? []) {
    const moment = targetTime(rule, target, zone);
    if (
      !Number.isInteger(rule.minutes) ||
      rule.minutes > 0 ||
      rule.minutes < -525600
    )
      return "请输入 0 到 525600 之间的整数分钟。";
    if (!moment || !Number.isFinite(Date.parse(moment)))
      return "请补全提醒时间，或移除这条提醒。";
  }
  return "";
}

export function ReminderEditor({
  target,
  change,
}: {
  target: Target;
  change: (list: ReminderRule[]) => void;
}) {
  const zone = useLibrary().data!.preferences.timezone || "Asia/Shanghai";
  const rules = target.reminders ?? [];
  if (!capabilities()?.reminders_enabled)
    return <small>本次不提醒。可在设置中启用提醒。</small>;
  function add(anchor: ReminderRule["anchor"]): ReminderRule {
    return anchor === "fixed"
      ? { anchor, minutes: 0 }
      : { anchor, minutes: 0, clock: "09:00" };
  }
  return (
    <div className="reminder-editor">
      <div className="reminder-tools">
        <strong>{rules.length ? "提醒" : "本次不提醒"}</strong>
        <button
          type="button"
          className="text-button"
          disabled={rules.length >= 12}
          onClick={() =>
            change([
              ...rules,
              add(target.startAt ? "start" : target.endAt ? "end" : "fixed"),
            ])
          }
        >
          ＋ 添加提醒
        </button>
      </div>
      {rules.map((rule, index) => {
        const set = (next: ReminderRule) =>
          change(rules.map((r, i) => (i === index ? next : r)));
        const boundary =
          rule.anchor === "start" ? target.startAt : target.endAt;
        const moment = targetTime(rule, target, zone);
        return (
          <div key={index} className="reminder-rule">
            <div className="reminder-tools">
              <select
                className="form-input"
                aria-label="提醒依据"
                value={rule.anchor}
                onChange={(e) =>
                  set(add(e.target.value as ReminderRule["anchor"]))
                }
              >
                {(["start", "end", "fixed"] as const).map((key) => (
                  <option
                    key={key}
                    value={key}
                    disabled={
                      key === "start"
                        ? !target.startAt
                        : key === "end"
                          ? !target.endAt
                          : false
                    }
                  >
                    {anchorText[key]}
                  </option>
                ))}
              </select>
              <button
                type="button"
                className="text-button"
                onClick={() => change(rules.filter((_, i) => i !== index))}
              >
                移除提醒
              </button>
            </div>
            {rule.anchor === "fixed" ? (
              <>
                <input
                  className="form-input"
                  type="datetime-local"
                  aria-label="指定提醒时刻"
                  value={rule.at ? inZone(rule.at, zone).slice(0, 16) : ""}
                  onChange={(e) =>
                    set({ ...rule, at: offsets(e.target.value, zone)[0] })
                  }
                />
                <small>改期时保留此时刻。</small>
              </>
            ) : (
              <div className="reminder-tools">
                {boundary?.length === 10 && (
                  <input
                    className="form-input"
                    type="time"
                    aria-label="当日提醒基准时刻"
                    value={rule.clock || ""}
                    onChange={(e) => set({ ...rule, clock: e.target.value })}
                  />
                )}
                <select
                  className="form-input"
                  aria-label="提醒提前量"
                  value={
                    [0, -10, -60, -1440, -2880, -4320, -10080].includes(
                      rule.minutes,
                    )
                      ? rule.minutes
                      : "custom"
                  }
                  onChange={(e) =>
                    set({
                      ...rule,
                      minutes:
                        e.target.value === "custom"
                          ? -15
                          : Number(e.target.value),
                    })
                  }
                >
                  <option value="0">准时</option>
                  <option value="-10">提前 10 分钟</option>
                  <option value="-60">提前 1 小时</option>
                  {[1, 2, 3, 7].map((n) => (
                    <option value={-1440 * n} key={n}>
                      提前 {n} 天
                    </option>
                  ))}
                  <option value="custom">自定义</option>
                </select>
                <label>
                  提前（分钟）
                  <input
                    className="form-input"
                    type="number"
                    min={0}
                    max={525600}
                    value={-rule.minutes}
                    onChange={(e) =>
                      set({ ...rule, minutes: -Number(e.target.value) })
                    }
                  />
                </label>
              </div>
            )}
            {moment && (
              <small>
                提醒时间 {inZone(moment, zone).slice(0, 16).replace("T", " ")}
                {Date.parse(moment) <= Date.now() &&
                  " · 已过时，请改期或移除提醒"}
              </small>
            )}
          </div>
        );
      })}
      {reminderError(target, zone) && (
        <small role="alert">{reminderError(target, zone)}</small>
      )}
    </div>
  );
}

type Instance = {
  id: string;
  entity_type: "task" | "project";
  entity_id: string;
  revision: string;
  title: string;
  due_at: string;
  missed: boolean;
};
const url = (item: Instance) =>
  item.entity_type === "task"
    ? "/planner?task=" + item.entity_id
    : "/projects/" + item.entity_id;
const deviceKey = () => "gulunote.reminders." + libraryScope();

export function ReminderCenter() {
  const { data, mode, accessDenied } = useLibrary();
  const enabled =
    mode === "api" && !accessDenied && !!capabilities()?.reminders_enabled;
  const key = deviceKey();
  useEffect(() => {
    if (!enabled) return;
    let live = true;
    const handled = new Set<string>();
    async function poll() {
      try {
        const device = localStorage.getItem(key);
        if (
          !device ||
          !("Notification" in window) ||
          Notification.permission !== "granted"
        )
          return;
        const pending = await api("/reminders");
        if (!live || !sameScope(data?.taskScope, pending)) return;
        for (const item of pending.items as Instance[]) {
          if (item.missed || handled.has(item.id)) continue;
          const result = await write("/reminders/" + item.id, {
            action: "claim",
            device,
            ...data?.taskScope,
          });
          if (!live || localStorage.getItem(key) !== device) return;
          handled.add(item.id);
          if (!result.claimed) continue;
          const popup = new Notification(
            item.entity_type === "task" ? "任务提醒" : "项目提醒",
            {
              body: new Date(item.due_at).toLocaleString("zh-CN", {
                timeZone: data?.preferences.timezone,
              }),
              tag: item.id,
            },
          );
          popup.onclick = () => {
            window.focus();
            window.open(url(item), "_blank", "noopener");
            popup.close();
          };
        }
      } catch {
        // 未取得系统通知能力时，实例仍在站内清单。
      }
    }
    const timer = setInterval(poll, 15000);
    void poll();
    window.addEventListener("gulunote:reminders", poll);
    return () => {
      live = false;
      clearInterval(timer);
      window.removeEventListener("gulunote:reminders", poll);
    };
  }, [enabled, key, data?.preferences.timezone]);
  return null;
}

type ProjectTarget = {
  id: string;
  title: string;
  start_at: string;
  end_at: string;
  revision: string;
  edit_token: string;
  library_epoch: string;
  library_id: string;
  authorization_version: string;
  reminders: ReminderRule[];
};
function ProjectReminder({ id, close }: { id: string; close: () => void }) {
  const { data, notify } = useLibrary();
  const path = "/reminders/projects/" + encodeURIComponent(id);
  const [row, set] = useState<ProjectTarget>();
  const [error, fail] = useState("");
  const [busy, wait] = useState(false);
  useEffect(() => {
    let live = true;
    void api<ProjectTarget>(path)
      .then((r) => {
        if (live) set(r);
      })
      .catch((e) => {
        if (live) fail(e.message);
      });
    return () => {
      live = false;
    };
  }, [path]);
  async function save() {
    if (!row || busy) return;
    wait(true);
    try {
      const {
        revision,
        library_id,
        library_epoch,
        authorization_version,
        edit_token,
        reminders,
      } = row;
      await write(
        path,
        {
          expected_revision: revision,
          library_id,
          library_epoch,
          authorization_version,
          edit_token,
          reminders,
        },
        "PUT",
      );
      close();
      notify("项目提醒已保存");
    } catch (e) {
      fail((e as Error).message);
    } finally {
      wait(false);
    }
  }
  const target = {
    startAt: row?.start_at,
    endAt: row?.end_at,
    reminders: row?.reminders,
  };
  return (
    <Modal
      title="项目提醒"
      confirmDiscard
      onClose={() => {
        if (!busy) close();
      }}
      footer={
        <button
          className="primary"
          disabled={
            !row ||
            busy ||
            !!reminderError(
              target,
              data!.preferences.timezone || "Asia/Shanghai",
            )
          }
          onClick={save}
        >
          保存提醒
        </button>
      }
    >
      {row && (
        <>
          <h3>{row.title}</h3>
          <ReminderEditor
            target={target}
            change={(reminders) => set({ ...row, reminders })}
          />
        </>
      )}
      {error && <p role="alert">{error}</p>}
    </Modal>
  );
}

export function ReminderPanel() {
  const { data, accessDenied, runTask } = useLibrary();
  const [params, setParams] = useSearchParams();
  const project = params.get("remindProject");
  const [items, show] = useState<Instance[]>();
  const [error, fail] = useState("");
  const [notice, inform] = useState("");
  const [busy, wait] = useState(false);
  const [attempt, retry] = useState(0);
  const key = deviceKey();
  const [system, enable] = useState(false);
  useEffect(() => {
    const read = () => {
      try {
        enable(!!localStorage.getItem(key));
      } catch {
        enable(false);
      }
    };
    read();
    window.addEventListener("storage", read);
    return () => window.removeEventListener("storage", read);
  }, [key]);
  const enabled = !!capabilities()?.reminders_enabled && !accessDenied;
  useEffect(() => {
    if (!enabled) return;
    let live = true;
    const load = async () => {
      try {
        const page = await api("/reminders");
        if (live && sameScope(data?.taskScope, page)) {
          show(page.items);
          fail("");
        }
      } catch (e) {
        if (live) fail((e as Error).message);
      }
    };
    void load();
    const timer = setInterval(load, 20000);
    return () => {
      live = false;
      clearInterval(timer);
    };
  }, [enabled, key, attempt, data?.tasks]);
  async function toggle() {
    try {
      if (system) {
        localStorage.removeItem(key);
        enable(false);
        inform("");
        return;
      }
      if (
        !("Notification" in window) ||
        (await Notification.requestPermission()) !== "granted"
      ) {
        inform("系统通知不可用，仍会保留站内提醒。");
        return;
      }
      const device = localStorage.getItem(key + ".device") || uid();
      localStorage.setItem(key + ".device", device);
      localStorage.setItem(key, device);
      enable(true);
      inform("");
      window.dispatchEvent(new Event("gulunote:reminders"));
    } catch {
      inform("系统通知未启用，请在这里查看提醒。");
    }
  }
  async function resolve(
    item: Instance,
    action: "snooze" | "ignore" | "complete",
  ) {
    if (busy) return;
    wait(true);
    try {
      if (action === "complete") {
        const task = readTask(await api("/tasks/" + item.entity_id));
        if (
          !sameScope(task.scope, data?.taskScope) ||
          task.revision !== item.revision ||
          !task.reminderIds?.includes(item.id)
        )
          throw Error("请刷新事项。");
        await runTask({ type: "task.complete", task, completed: true });
      } else
        await write("/reminders/" + item.id, { action, ...data?.taskScope });
      show(items?.filter((r) => r.id !== item.id));
      retry((n) => n + 1);
      inform("");
    } catch (e) {
      inform((e as Error).message);
    } finally {
      wait(false);
    }
  }
  if (!enabled)
    return project ? <p>当前不可设置项目提醒，请检查功能设置。</p> : null;
  return (
    <>
      {project && (
        <ProjectReminder
          key={project}
          id={project}
          close={() => {
            const next = new URLSearchParams(params);
            next.delete("remindProject");
            setParams(next, { replace: true });
          }}
        />
      )}
      <details className="reminder-panel">
        <summary>
          站内提醒 {items?.length ?? "…"}
          {items?.some((i) => i.missed) && " · 有错过的提醒"}
        </summary>
        <div className="reminder-tools">
          <button className="text-button" onClick={toggle}>
            {system ? "关闭本机系统通知" : "启用本机系统通知"}
          </button>
          <button className="text-button" onClick={() => retry((n) => n + 1)}>
            刷新提醒
          </button>
        </div>
        {(error || notice) && <p role="status">{error || notice}</p>}
        {items?.map((item) => (
          <div key={item.id} className="reminder-tools reminder-row">
            <Link to={url(item)}>{item.title}</Link>
            <small>
              {item.missed ? "错过的提醒" : "到时提醒"} ·{" "}
              {inZone(
                item.due_at,
                data!.preferences.timezone || "Asia/Shanghai",
              )
                .slice(0, 16)
                .replace("T", " ")}
            </small>
            <button
              className="text-button"
              disabled={busy}
              onClick={() => resolve(item, "snooze")}
            >
              稍后 10 分钟
            </button>
            {item.entity_type === "task" && (
              <button
                className="text-button"
                disabled={busy}
                onClick={() => resolve(item, "complete")}
              >
                完成
              </button>
            )}
            <button
              className="text-button"
              disabled={busy}
              onClick={() => resolve(item, "ignore")}
            >
              忽略
            </button>
          </div>
        ))}
      </details>
    </>
  );
}

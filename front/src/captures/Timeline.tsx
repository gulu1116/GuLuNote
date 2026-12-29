import { isNetworkError } from "../lib/network-errors";
import { Periods } from "./Periods";
import { normalizePlanDate, plainText, shiftPlanDate } from "../lib/domain";
import { calendarLabel, dayQuery } from "./calendar";
import { useEffect, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { AnchoredMenu, CardIcon, Icon, Modal } from "../components/Primitives";
import { ask as askConfirm } from "../lib/confirm";
import { useLibrary } from "../data/context";
import { api, libraryScope, write } from "../data/session";
import { ensureServerNote, writeRecoverable } from "../data/server";
import { today } from "../data/types";
import { copyText } from "../lib/clipboard";
import {
  expected,
  settleDay,
  toggleLine,
  flags,
  scope,
  timeLabel,
  updated,
  message,
  type Capture,
  type Timeline,
} from "./client";
import { Convert } from "./Conversion";
import { Composer, preferences } from "./Composer";

function useTimeline({
  trash = false,
  compact = false,
  picked = "",
  current = "",
} = {}) {
  const { disconnected } = useLibrary();
  const [page, setPage] = useState<Timeline>();
  const [q, query] = useState("");
  const [manage, management] = useState(false);
  const [unprocessed, filter] = useState(compact);
  const [limit, windowSize] = useState(
    Number(localStorage.getItem("captures.window." + libraryScope()) || 365),
  );
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [version, refresh] = useState(0);
  const pending = useRef(0);
  const enabled = flags().capture_enabled;
  async function load(before?: string) {
    const request = ++pending.current;
    setBusy(true);
    try {
      const params = new URLSearchParams({
        days: "30",
        limit: String(limit),
        q,
        unprocessed: String(unprocessed),
        manage: String(manage),
        trash: String(trash),
      });
      if (picked) {
        for (const [key, value] of Object.entries(dayQuery(picked, current)))
          params.set(key, value);
      } else if (before) params.set("before", before);
      const next = await api<Timeline>("/captures?" + params);
      if (request !== pending.current) return;
      if (picked) {
        next.items = next.items.filter((item) => item.day_key === picked);
        next.next_before = undefined;
      }
      setPage((previous) =>
        before && previous
          ? { ...next, items: previous.items.concat(next.items) }
          : next,
      );
      setError("");
    } catch (e) {
      if (request === pending.current) {
        setError(
          isNetworkError(e)
            ? trash
              ? "暂时无法读取已回收的速记。"
              : "暂时无法读取速记，仍可在本机记录。"
            : message(e),
        );
      }
    } finally {
      if (request === pending.current) setBusy(false);
    }
  }
  useEffect(() => {
    if (!enabled) {
      setPage(undefined);
      return;
    }
    const timer = setTimeout(() => void load(), q ? 180 : 0);
    return () => {
      clearTimeout(timer);
      pending.current++;
    };
  }, [
    q,
    manage,
    unprocessed,
    limit,
    enabled,
    version,
    picked,
    current,
    disconnected,
  ]);
  useEffect(() => {
    const reload = () => refresh((x) => x + 1);
    window.addEventListener("gulunote:captures", reload);
    return () => window.removeEventListener("gulunote:captures", reload);
  }, []);
  return {
    page,
    load,
    error,
    busy,
    query,
    q,
    manage,
    management,
    unprocessed,
    filter,
    limit,
    windowSize,
  };
}

export function CaptureEntry({
  row,
  diary = false,
}: {
  row: Capture;
  diary?: boolean;
}) {
  const { notify, replace } = useLibrary();
  const navigate = useNavigate();
  const boxes = new Map(row.checkboxes?.map((item) => [item.position, item]));
  const [editing, edit] = useState(false);
  const [menu, setMenu] = useState<HTMLButtonElement>();
  const [text, setText] = useState(row.markdown);
  const [error, setError] = useState("");
  const [correction, setCorrection] = useState(false);
  const [at, setAt] = useState(row.captured_at);
  const [diff, setDiff] = useState<any>();
  const [busy, setBusy] = useState(false);
  const base = "/captures/" + row.id;
  const attached = row.projection_state === "attached";
  const period = flags().period_enabled;
  const prefs = preferences();
  const original = useRef(row);
  async function change(action = "", payload: object = {}, source = row) {
    setError("");
    setBusy(true);
    try {
      const result = await writeRecoverable(
        base + action,
        { ...expected(source), ...payload },
        source.id,
      );
      edit(false);
      setCorrection(false);
      updated();
      if (action === "/trash") notify("已移入回收站，可在速记回收站恢复");
      if (action === "/attach-day" && result.projection_state === "attached")
        notify("已补入 " + row.day_key + " 的日记");
    } catch (e) {
      setError("请核对原文与当前版本 · " + message(e));
    } finally {
      setBusy(false);
    }
  }
  async function patch(payload: object) {
    try {
      setBusy(true);
      await write(base, { ...expected(original.current), ...payload }, "PATCH");
      edit(false);
      setCorrection(false);
      setError("");
      updated();
    } catch (e) {
      setError("原文可能已变化，输入已保留 · " + message(e));
      updated();
    } finally {
      setBusy(false);
    }
  }
  function openTime() {
    original.current = row;
    setCorrection(true);
    setAt(row.captured_at);
    setDiff(undefined);
  }
  const stamp = (
    <time
      className={prefs.timestamps && prefs.highlight ? "capture-accent" : ""}
      dateTime={row.captured_at}
      title={
        row.timezone + " · 同步于 " + new Date(row.synced_at).toLocaleString()
      }
    >
      {timeLabel(row)}
    </time>
  );
  return (
    <article className="capture-entry" id={"entry-" + row.id} tabIndex={-1}>
      <header>
        {!diary && attached && period && !row.trashed_at ? (
          <Link
            title="在日记中查看这条速记"
            to={"/notes/" + row.note_id + "?capture=" + row.id}
            onClick={(e) => {
              if (
                e.ctrlKey ||
                e.metaKey ||
                e.shiftKey ||
                e.altKey ||
                !row.note_id
              )
                return;
              e.preventDefault();
              void ensureServerNote(row.note_id, true)
                .then((data) => {
                  replace(data);
                  navigate("/notes/" + row.note_id + "?capture=" + row.id);
                })
                .catch((e) => setError(message(e)));
            }}
          >
            {stamp} <Icon name="journal" />
          </Link>
        ) : (
          stamp
        )}
        {row.processed && <small>已处理</small>}
        {period && !attached && !row.trashed_at && (
          <small>
            {row.projection_state === "pending"
              ? "未写日记"
              : row.projection_state === "trashed"
                ? "日记已回收"
                : "原位置待核对"}
          </small>
        )}
        {flags().capture_enabled &&
          (row.trashed_at ? (
            <button
              className="text-button capture-entry-action"
              disabled={busy}
              onClick={() => void change("/restore")}
            >
              恢复速记
            </button>
          ) : (
            <button
              className="icon-btn capture-entry-action"
              aria-label="更多速记操作"
              aria-haspopup="menu"
              aria-expanded={!!menu}
              disabled={busy}
              onClick={(e) => setMenu(menu ? undefined : e.currentTarget)}
            >
              <Icon name="more" />
            </button>
          ))}
      </header>
      <div className="capture-text">
        {boxes.size
          ? row.markdown.split(/\r\n|\r|\n/).map((text, index) => {
              const box = boxes.get(index);
              if (!box) return <div key={index}>{text || "\u00a0"}</div>;
              const promoted =
                box.line_id &&
                row.targets.some(
                  (t) => t.line_id === box.line_id && t.target_type === "task",
                );
              return (
                <label key={index} className="capture-check">
                  <input
                    type="checkbox"
                    aria-label={box.excerpt}
                    checked={box.checked}
                    disabled={busy || !!promoted || !flags().capture_enabled}
                    onChange={() => {
                      original.current = row;
                      void patch({ markdown: toggleLine(row.markdown, box) });
                    }}
                  />
                  <span>{box.excerpt}</span>
                  {promoted && <small>已转任务</small>}
                </label>
              );
            })
          : row.markdown}
      </div>
      {!!row.assets.length && (
        <div className="capture-files">
          {row.assets.map((a) => (
            <a
              key={a.id}
              href={"/api/v1/assets/" + a.id + "/download"}
              download={a.name}
            >
              {a.mime.startsWith("image/") && (
                <img
                  loading="lazy"
                  src={"/api/v1/assets/" + a.id + "/download"}
                  alt={a.name}
                />
              )}
              {a.name}
            </a>
          ))}
        </div>
      )}
      {flags().capture_enabled && !row.trashed_at && (
        <Convert
          origin={row}
          kind="capture"
          renderTrigger={(openConversion, label) =>
            menu && (
              <AnchoredMenu
                anchor={menu}
                label="更多速记操作"
                onClose={() => setMenu(undefined)}
              >
                <button
                  onClick={() => {
                    original.current = row;
                    void patch({ processed: !row.processed });
                  }}
                >
                  {row.processed ? "标为未处理" : "标为已处理"}
                </button>
                <button
                  onClick={() => {
                    original.current = row;
                    setText(row.markdown);
                    edit(true);
                  }}
                >
                  编辑
                </button>

                <button onClick={openConversion}>{label}</button>
                <button
                  onClick={() =>
                    void copyText(row.markdown)
                      .then(() => notify("已复制"))
                      .catch((e) => setError(message(e)))
                  }
                >
                  复制
                </button>
                <button onClick={openTime}>更正时间</button>
                {!attached && flags().period_enabled && (
                  <>
                    {row.projection_state === "trashed" && (
                      <button onClick={() => navigate("/trash")}>
                        前往恢复日记
                      </button>
                    )}
                    <button
                      disabled={busy}
                      onClick={async () => {
                        const repair =
                          row.projection_state === "trashed"
                            ? "replace"
                            : row.projection_state.startsWith("missing")
                              ? "repair"
                              : undefined;
                        if (
                          await askConfirm({
                            title:
                              repair === "replace"
                                ? "解绑另建"
                                : repair
                                  ? "修复捕捉区"
                                  : "补入日记",
                            message:
                              row.day_key +
                              " · " +
                              (repair === "replace"
                                ? "解除已回收日记的绑定，另建日记？"
                                : repair
                                  ? "在文末恢复缺失的捕捉标记？"
                                  : "只将这条原记录补入当日日记？"),
                            confirm:
                              repair === "replace"
                                ? "解绑另建"
                                : repair
                                  ? "修复"
                                  : "补入日记",
                            danger: repair === "replace",
                          })
                        )
                          void change("/attach-day", { repair });
                      }}
                    >
                      {row.projection_state === "trashed"
                        ? "解绑另建"
                        : row.projection_state.startsWith("missing")
                          ? "修复捕捉区"
                          : "补入日记"}
                    </button>
                    {row.projection_state !== "pending" && (
                      <button
                        onClick={() =>
                          void change("/attach-day", { repair: "detach" })
                        }
                      >
                        仅解除失效引用
                      </button>
                    )}
                  </>
                )}
                <button
                  disabled={busy}
                  onClick={async () => {
                    if (
                      !prefs.confirmTrash ||
                      (await askConfirm({
                        title: "移入回收站",
                        message: "这条速记会移入速记回收站，可以在那里恢复。",
                        confirm: "移入回收站",
                        danger: true,
                      }))
                    )
                      void change("/trash");
                  }}
                >
                  移入回收站
                </button>
              </AnchoredMenu>
            )
          }
        />
      )}
      {error && <p role="alert">{error}</p>}
      {editing && (
        <Modal title="编辑速记" onClose={() => edit(false)}>
          <div className="capture-compose">
            <label>
              原时间 · {timeLabel(original.current)}{" "}
              {prefs.timestamps && prefs.lock ? "（已锁定）" : ""}
            </label>
            <textarea
              rows={6}
              value={text}
              onChange={(e) => setText(e.target.value)}
              onKeyDown={(e) => {
                const area = e.currentTarget;
                if (
                  !prefs.timestamps ||
                  !prefs.continue ||
                  e.key !== "Enter" ||
                  e.shiftKey ||
                  e.nativeEvent.isComposing ||
                  e.keyCode === 229 ||
                  area.selectionStart !== text.length ||
                  text.split(/^(?:```|~~~)/m).length % 2 === 0
                )
                  return;
                e.preventDefault();
                setText(
                  text +
                    "\n" +
                    new Date().toLocaleTimeString("zh-CN", {
                      timeZone: row.timezone,
                      hour: "2-digit",
                      minute: "2-digit",
                    }) +
                    " ",
                );
              }}
            />
            {error && (
              <p role="alert">
                {error} · 当前原文 {row.markdown}
              </p>
            )}
            <button
              className="primary"
              disabled={busy || Array.from(text).length > 20000}
              onClick={() => void patch({ markdown: text })}
            >
              保存修改
            </button>
          </div>
        </Modal>
      )}
      {correction && (
        <Modal title="更正捕捉时间" onClose={() => setCorrection(false)}>
          <label>
            带偏移的时间 · 原库区 {row.timezone}
            <input
              value={at}
              onChange={(e) => {
                setAt(e.target.value);
                setDiff(undefined);
              }}
            />
          </label>
          {diff ? (
            <>
              <p>
                {diff.before} → {diff.after} ·{" "}
                {diff.target_id ? "写入已有日记" : "目标日记未建立"}
              </p>
              <button
                className="primary"
                disabled={busy}
                onClick={() =>
                  void patch({
                    captured_at: at,
                    preview_token: diff.preview_token,
                  })
                }
              >
                确认更正
              </button>
            </>
          ) : (
            <button
              onClick={() =>
                void write(base + "/time-preview", {
                  ...expected(original.current),
                  captured_at: at,
                })
                  .then(setDiff)
                  .catch((e) => setError(message(e)))
              }
            >
              预览受影响日记
            </button>
          )}
          {error && <p role="alert">{error}</p>}
        </Modal>
      )}
    </article>
  );
}

export function CapturePage() {
  const { data, notify, replace } = useLibrary();
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const { capture_enabled: capture, period_enabled: period } = flags();
  const zone = data?.preferences.timezone;
  const [current, setCurrent] = useState(() => today(zone));
  useEffect(() => {
    const check = () => setCurrent(today(zone));
    check();
    const timer = setInterval(check, 30000);
    window.addEventListener("focus", check);
    return () => {
      clearInterval(timer);
      window.removeEventListener("focus", check);
    };
  }, [zone]);
  const day = normalizePlanDate("day", params.get("day") || "") || current;
  const picked = day === current ? "" : day;
  const {
    page,
    load,
    error,
    busy,
    q,
    query,
    unprocessed,
    filter,
    limit,
    windowSize,
    manage,
    management,
  } = useTimeline({ picked, current });
  const [menu, setMenu] = useState<HTMLButtonElement>();
  const [filters, setFilters] = useState(false);
  const [periods, setPeriods] = useState(false);
  const [opening, setOpening] = useState(false);
  const [confirmDay, ask] = useState("");
  const pageRef = useRef<HTMLDivElement>(null);
  const rows = (page?.items || []).filter(
    (row) => !picked || row.day_key === day,
  );
  const groups = new Map<string, Capture[]>();
  for (const row of rows) {
    if (!groups.has(row.day_key)) groups.set(row.day_key, []);
    groups.get(row.day_key)!.push(row);
  }
  async function open(key: string, create = false) {
    if (opening) return;
    setOpening(true);
    try {
      if (!create && capture) await settleDay(key);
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
      setOpening(false);
    }
  }
  function resetFilters() {
    query("");
    filter(false);
    setFilters(false);
  }
  function pick(key: string) {
    if (!key) return;
    setParams(key === current ? {} : { day: key }, { replace: true });
    management(false);
    resetFilters();
    pageRef.current?.scrollTo(0, 0);
  }
  function locate(id: string) {
    const target = document.getElementById(id);
    if (!target) return;
    const block = target.closest("details");
    if (block) block.open = true;
    target.scrollIntoView({ block: "center" });
    target.focus();
  }
  const located = useRef("");
  useEffect(() => {
    const id = location.hash.slice(1);
    if (
      page &&
      id.startsWith("entry-") &&
      located.current !== id &&
      document.getElementById(id)
    ) {
      locate(id);
      located.current = id;
    }
  }, [page]);
  if (!capture && !period)
    return (
      <section className="capture-page">
        <h1>日记录与速记</h1>
        <p>
          日记录与速记已关闭。<Link to="/settings/features">前往功能设置</Link>
        </p>
      </section>
    );
  if (params.has("quick") && capture)
    return (
      <section className="capture-page glass">
        <Composer sourceId={params.get("source") || undefined} modal />
      </section>
    );
  const previous = shiftPlanDate("day", day, -1),
    next = shiftPlanDate("day", day, 1);
  return (
    <div className="capture-page" ref={pageRef}>
      <header className="capture-calendar">
        <button
          aria-label="前一天"
          title="前一天"
          className="icon-btn"
          disabled={!previous}
          onClick={() => pick(previous)}
        >
          <Icon name="chevron-left" />
        </button>
        <h1>
          <label className="capture-date">
            <span>{calendarLabel(day, current)}</span>
            <Icon name="calendar" />
            <input
              aria-label="定位日期"
              type="date"
              max={period ? undefined : current}
              value={day}
              onClick={(e) => {
                if (
                  e.isTrusted &&
                  e.detail > 0 &&
                  navigator.userActivation?.isActive
                )
                  e.currentTarget.showPicker?.();
              }}
              onChange={(e) => {
                if (e.target.validity.valid) pick(e.target.value);
              }}
            />
          </label>
        </h1>
        <button
          aria-label="后一天"
          title="后一天"
          className="icon-btn"
          disabled={!next || (!period && day >= current)}
          onClick={() => pick(next)}
        >
          <Icon name="chevron-right" />
        </button>
        <div className="capture-calendar-tools">
          {period && capture && (
            <button
              className="secondary capture-diary"
              disabled={opening}
              onClick={() => void open(day)}
            >
              <Icon name="journal" />
              {opening ? "正在打开…" : picked ? "打开日记" : "今日日记"}
            </button>
          )}
          <button
            className="icon-btn"
            aria-label="更多记录操作"
            title="更多记录操作"
            aria-expanded={!!menu}
            aria-haspopup="menu"
            onClick={(e) => setMenu(menu ? undefined : e.currentTarget)}
          >
            <Icon name="more" />
          </button>
        </div>
        {menu && (
          <AnchoredMenu
            label="更多记录操作"
            anchor={menu}
            onClose={() => setMenu(undefined)}
          >
            <button
              role="menuitem"
              onClick={() => navigate("/planner?view=day&date=" + day)}
            >
              当日计划
            </button>
            {flags().habits_enabled && day <= current && (
              <button
                role="menuitem"
                onClick={() => navigate("/tools/habits?day=" + day)}
              >
                当日打卡
              </button>
            )}
            {period && (
              <button role="menuitem" onClick={() => setPeriods(true)}>
                周期笔记
              </button>
            )}
            {capture && (
              <>
                {flags().inline_todos_enabled && (
                  <button
                    role="menuitem"
                    onClick={() => navigate("/planner?view=inline")}
                  >
                    文内待办
                  </button>
                )}
                <button
                  role="menuitem"
                  onClick={() => {
                    pick(current);
                    management(!manage);
                  }}
                >
                  {manage ? "返回最近记录" : "管理全部记录"}
                </button>
                {rows.length > 0 && (
                  <button
                    role="menuitem"
                    onClick={() =>
                      locate(
                        "entry-" +
                          rows[Math.floor(Math.random() * rows.length)].id,
                      )
                    }
                  >
                    随机回看
                  </button>
                )}
                <button role="menuitem" onClick={() => navigate("/trash")}>
                  回收站
                </button>
              </>
            )}
          </AnchoredMenu>
        )}
      </header>
      {periods && period && (
        <Periods initial={day} close={() => setPeriods(false)} />
      )}
      {confirmDay && period && (
        <Modal title="新建日记" onClose={() => ask("")}>
          <p>{calendarLabel(confirmDay, current)} 还没有日记。</p>
          <div className="action-row">
            <button
              className="primary"
              disabled={opening}
              onClick={() => void open(confirmDay, true)}
            >
              创建并打开
            </button>
            <button
              className="secondary"
              disabled={opening}
              onClick={() => ask("")}
            >
              取消
            </button>
          </div>
        </Modal>
      )}
      {!capture ? (
        <section className="capture-only-diary">
          <h2>{picked ? "当日日记" : "今日日记"}</h2>
          <button
            className="primary"
            disabled={opening}
            onClick={() => void open(day)}
          >
            <Icon name="journal" /> 打开日记
          </button>
          {picked && (
            <button className="text-button" onClick={() => pick(current)}>
              回到今天
            </button>
          )}
        </section>
      ) : (
        <>
          <section
            hidden={!!picked || manage}
            className="capture-compose-panel"
          >
            <Composer />
          </section>
          <div className="capture-timeline-head">
            <h2>{picked ? "当日速记" : manage ? "全部速记" : "速记时间线"}</h2>
            {(picked || manage) && (
              <button className="text-button" onClick={() => pick(current)}>
                回到今天
              </button>
            )}
            <button
              className="text-button"
              aria-expanded={filters}
              aria-controls="capture-filters"
              onClick={() => (filters ? resetFilters() : setFilters(true))}
            >
              <Icon name={filters ? "close" : "search"} />
              {filters ? "收起并清除" : "搜索与筛选"}
            </button>
          </div>
          {filters && (
            <div
              className="capture-search"
              id="capture-filters"
              onKeyDown={(e) => {
                if (e.key === "Escape") resetFilters();
              }}
            >
              <input
                type="search"
                autoFocus
                aria-label="搜索速记"
                placeholder="搜索速记"
                value={q}
                onChange={(e) => query(e.target.value)}
              />
              <label>
                <input
                  type="checkbox"
                  checked={unprocessed}
                  onChange={(e) => filter(e.target.checked)}
                />
                仅未处理
              </label>
              {!picked && !manage && (
                <select
                  value={limit}
                  aria-label="回看天数"
                  onChange={(e) => {
                    windowSize(Number(e.target.value));
                    localStorage.setItem(
                      "captures.window." + libraryScope(),
                      e.target.value,
                    );
                  }}
                >
                  {[30, 60, 90, 120, 180, 365].map((n) => (
                    <option key={n} value={n}>
                      近 {n} 天
                    </option>
                  ))}
                </select>
              )}
            </div>
          )}
          {error && (
            <p role="alert">
              {error}
              <button className="text-button" onClick={() => void load()}>
                重试
              </button>
            </p>
          )}
          {Array.from(groups, ([key, items]) => (
            <details
              className="capture-day"
              key={key}
              open
              id={"day-" + key}
              tabIndex={-1}
            >
              <summary>
                {key === current
                  ? "今天"
                  : key === shiftPlanDate("day", current, -1)
                    ? "昨天"
                    : calendarLabel(key, current)}
                <small>{items.length} 条</small>
              </summary>
              {period && key !== day && (
                <button
                  className="text-button day-link"
                  disabled={opening}
                  onClick={() => void open(key)}
                >
                  打开日记
                </button>
              )}
              {items.map((row) => (
                <CaptureEntry key={row.id} row={row} />
              ))}
            </details>
          ))}
          {!groups.size && !error && (
            <p className="capture-empty" role="status">
              {busy || !page
                ? "正在读取速记…"
                : q || unprocessed
                  ? "没有符合筛选条件的速记。"
                  : picked
                    ? "这一天没有速记。"
                    : manage
                      ? "还没有速记。"
                      : "最近没有速记，在上方写下第一条吧。"}
            </p>
          )}
          {!picked && page?.next_before && (
            <button
              className="text-button capture-earlier"
              disabled={busy}
              onClick={() => void load(page.next_before)}
            >
              {busy ? "正在读取…" : "查看更早的速记"}
            </button>
          )}
        </>
      )}
    </div>
  );
}

export function CaptureTrash({ search = "" }: { search?: string }) {
  const { page, error, load } = useTimeline({ trash: true });
  if (!flags().capture_enabled) return null;
  if (error)
    return (
      <p role="alert">
        {error}{" "}
        <button className="text-button" onClick={() => void load()}>
          重试
        </button>
      </p>
    );
  if (!page) return <p role="status">正在读取速记…</p>;
  const items = page.items.filter(
    (item) => !search || item.markdown.toLocaleLowerCase().includes(search),
  );
  if (!items.length) return null;
  return (
    <details className="capture-panel glass" open={!!search}>
      <summary>回收的速记 · {items.length}</summary>
      {items.map((row) => (
        <CaptureEntry key={row.id} row={row} />
      ))}
    </details>
  );
}

export function CaptureCard() {
  const { page, error, load } = useTimeline({ compact: true });
  if (!flags().capture_enabled) return null;
  return (
    <section className="glass capture-panel home-captures">
      <div className="capture-bar">
        <strong>
          <CardIcon name="edit" tone="amber" />
          未处理速记
        </strong>
        {page && <small title="最近 30 天">{page.items.length}</small>}
        <Link to="/captures" aria-label="查看全部速记" title="查看全部速记">
          <Icon name="arrow" />
        </Link>
      </div>
      <Composer />
      {error ? (
        <button className="text-button" onClick={() => void load()}>
          重新加载
        </button>
      ) : (
        <div className="capture-mini">
          {page?.items.slice(0, 3).map((r) => (
            <Link
              key={r.id}
              to={"/captures?day=" + r.day_key + "#entry-" + r.id}
              title={r.markdown.slice(0, 120)}
            >
              <time dateTime={r.captured_at}>
                {r.day_key === page.today
                  ? timeLabel(r)
                  : r.day_key.slice(5).replace("-", "/")}
              </time>
              <span>{plainText(r.markdown).slice(0, 70) || "附件记录"}</span>
            </Link>
          ))}
          {page && !page.items.length && <p>最近没有未处理的速记</p>}
        </div>
      )}
    </section>
  );
}

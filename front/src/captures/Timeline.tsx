import { PeriodButton } from "./Periods";
import { useEffect, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { AnchoredMenu, Icon, Modal } from "../components/Primitives";
import { useLibrary } from "../data/context";
import {
  api,
  ensureServerNote,
  libraryScope,
  write,
  writeRecoverable,
} from "../data/server";
import { today } from "../data/types";
import { copyText } from "../lib/clipboard";
import {
  expected,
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

function useTimeline({ trash = false, compact = false } = {}) {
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
      if (before) params.set("before", before);
      const next = await api<Timeline>("/captures?" + params);
      if (request !== pending.current) return;
      setPage((previous) =>
        before && previous
          ? { ...next, items: previous.items.concat(next.items) }
          : next,
      );
      setError("");
    } catch (e) {
      if (request === pending.current) setError(message(e));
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
  }, [q, manage, unprocessed, limit, enabled, version]);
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
        {!diary && attached ? (
          <Link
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
            {stamp} · 原日记
          </Link>
        ) : (
          stamp
        )}
        {row.processed && <small>已处理</small>}
        {!attached && !row.trashed_at && (
          <small>
            {row.projection_state === "pending"
              ? "未写日记"
              : row.projection_state === "trashed"
                ? "日记已回收"
                : "原位置待核对"}
          </small>
        )}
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
      {flags().capture_enabled && (
        <div className="capture-bar">
          {row.trashed_at ? (
            <button onClick={() => void change("/restore")}>恢复速记</button>
          ) : (
            <>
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
              <Convert origin={row} kind="capture" />
              <button
                aria-label="更多速记操作"
                aria-haspopup="menu"
                aria-expanded={!!menu}
                onClick={(e) => setMenu(menu ? undefined : e.currentTarget)}
              >
                <Icon name="more" />
              </button>
              {menu && (
                <AnchoredMenu
                  anchor={menu}
                  label="更多速记操作"
                  onClose={() => setMenu(undefined)}
                >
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
                  <button
                    disabled={busy}
                    onClick={() => {
                      if (!prefs.confirmTrash || confirm("移入速记回收站？"))
                        void change("/trash");
                    }}
                  >
                    移入回收站
                  </button>
                </AnchoredMenu>
              )}
              {!attached && flags().period_enabled && (
                <>
                  {row.projection_state === "trashed" && (
                    <Link to="/trash">前往恢复日记</Link>
                  )}
                  <button
                    disabled={busy}
                    onClick={() => {
                      const repair =
                        row.projection_state === "trashed"
                          ? "replace"
                          : row.projection_state.startsWith("missing")
                            ? "repair"
                            : undefined;
                      if (
                        confirm(
                          row.day_key +
                            " · " +
                            (repair === "replace"
                              ? "解除已回收日记的绑定，另建日记？"
                              : repair
                                ? "在文末恢复缺失的捕捉标记？"
                                : "只将这条原记录补入当日日记？"),
                        )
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
            </>
          )}
        </div>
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
  const [params] = useSearchParams();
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
  } = useTimeline();
  const [picked, setPicked] = useState("");
  const { capture_enabled: capture, period_enabled: period } = flags();
  const date = page?.today || today(data?.preferences.timezone);
  const groups = new Map<string, Capture[]>();
  for (const row of page?.items || [])
    groups.set(row.day_key, [...(groups.get(row.day_key) || []), row]);
  async function open(day: string) {
    try {
      const existing = await api("/day-records/" + day);
      if (existing.projection_state === "trashed") {
        navigate("/trash");
        return;
      }
      const result = existing.note_id
        ? existing
        : await writeRecoverable("/day-records/" + day + "/open", scope(), day);
      replace(await ensureServerNote(result.note_id, true));
      navigate("/notes/" + result.note_id);
    } catch (e) {
      notify(message(e));
    }
  }
  function locate(id: string) {
    const target = document.getElementById(id);
    if (!target) {
      notify("当前结果中没有该日记录，可继续向前加载");
      return;
    }
    const block = target.closest("details");
    if (block) block.open = true;
    target.scrollIntoView({ block: "center" });
    target.focus();
  }
  useEffect(() => {
    if (page && location.hash.startsWith("#entry-")) {
      const target = document.getElementById(location.hash.slice(1));
      if (target) locate(target.id);
    }
  }, [page]);
  if (!capture && !period) return <p>速记与日记录已关闭。</p>;
  if (params.has("quick") && capture)
    return (
      <section className="capture-page glass">
        <Composer sourceId={params.get("source") || undefined} modal />
      </section>
    );
  return (
    <div className="capture-page">
      <div className="page-head">
        <h1>{capture ? "速记时间线" : "日记录"}</h1>
        <input
          type="date"
          aria-label="定位日期"
          value={picked || date}
          onChange={(e) => {
            setPicked(e.target.value);
            if (capture) locate("day-" + e.target.value);
          }}
        />
        {period && (
          <button
            className="secondary"
            onClick={() => void open(picked || date)}
          >
            打开日记
          </button>
        )}
        {period && <PeriodButton day={picked || date} />}
      </div>
      {capture && (
        <>
          <section className="glass capture-panel">
            <Composer />
          </section>
          <div className="capture-bar capture-search">
            <input
              type="search"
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
            <button onClick={() => management(!manage)}>
              {manage ? "返回时间线" : "管理全部记录"}
            </button>
            <button
              onClick={() => {
                setPicked("");
                management(false);
                query("");
                filter(false);
                const container = document.querySelector(".capture-page");
                container?.scrollTo(0, 0);
                container?.scrollIntoView({ block: "nearest" });
              }}
            >
              回到今天
            </button>
            <button
              onClick={() => {
                const rows = page?.items || [];
                if (!rows.length) {
                  notify("没有符合条件的记录，请清除筛选");
                  return;
                }
                locate(
                  "entry-" + rows[Math.floor(Math.random() * rows.length)].id,
                );
              }}
            >
              随机回看
            </button>
          </div>
          {error && (
            <p role="alert">
              {error}
              <button onClick={() => void load()}>重试</button>
            </p>
          )}
          {Array.from(groups, ([day, items]) => (
            <details
              className="glass capture-panel"
              key={day}
              open
              id={"day-" + day}
              tabIndex={-1}
            >
              <summary>
                {day} · {items.length} 条
              </summary>
              {period && (
                <button
                  className="text-button day-link"
                  onClick={() => void open(day)}
                >
                  打开日记
                </button>
              )}
              {items.map((row) => (
                <CaptureEntry key={row.id} row={row} />
              ))}
            </details>
          ))}
          {!busy && !error && !groups.size && (
            <p className="capture-empty">
              {q || unprocessed
                ? "没有匹配的记录，试试修改筛选条件。"
                : "暂无记录，在上方写下第一条速记。"}
            </p>
          )}
          {page?.next_before && (
            <button
              className="secondary"
              disabled={busy}
              onClick={() => void load(page.next_before)}
            >
              继续向前加载
            </button>
          )}
        </>
      )}
    </div>
  );
}

export function CaptureTrash() {
  const { page } = useTimeline({ trash: true });
  if (!flags().capture_enabled || !page?.items.length) return null;
  return (
    <details className="capture-panel glass">
      <summary>速记回收站 · {page.items.length}</summary>
      {page.items.map((row) => (
        <CaptureEntry key={row.id} row={row} />
      ))}
    </details>
  );
}

export function CaptureCard() {
  const { page, error, load } = useTimeline({ compact: true });
  if (!flags().capture_enabled) return null;
  return (
    <section className="glass capture-panel">
      <div className="capture-bar">
        <strong>未处理速记</strong>
        <Link to="/captures">时间线</Link>
      </div>
      <Composer />
      {error && <button onClick={() => void load()}>重新加载</button>}
      {page?.items.slice(0, 6).map((r) => (
        <div key={r.id} className="capture-text">
          <Link to={"/captures#entry-" + r.id}>
            {timeLabel(r)} · {r.markdown.slice(0, 70) || "图片记录"}
          </Link>
        </div>
      ))}
    </section>
  );
}

import { WeekStrip } from "../components/WeekStrip";
import { Actions, type ActionSummary } from "../components/Actions";
import { WeekRhythm } from "../components/WeekRhythm";
import { CaptureCard, InlineTodos } from "../captures";
import {
  capabilities,
  libraryScope,
  readHome,
  type HomeData,
} from "../data/server";
import { demoMode } from "../data/repository";
import { useState, useRef, useEffect, type ReactNode } from "react";
import { Link, useNavigate, useOutletContext } from "react-router-dom";
import { useLibrary } from "../data/context";
import { isoWeek } from "../lib/report-periods";
import { today } from "../data/types";

import { NoteList } from "../components/NoteList";
import { CardIcon, Icon, Modal } from "../components/Primitives";

const greetings: [number, string][] = [
  [5, "夜深了"],
  [9, "早上好"],
  [12, "上午好"],
  [14, "中午好"],
  [18, "下午好"],
  [23, "晚上好"],
  [24, "夜深了"],
];
function hourIn(zone: string | undefined, at: number) {
  try {
    return Number(
      new Intl.DateTimeFormat("en-US", {
        timeZone: zone,
        hour: "numeric",
        hourCycle: "h23",
      }).format(at),
    );
  } catch {
    return new Date(at).getHours();
  }
}
/** 交付包“山月”线稿（assets/decor/mountain-moon.svg）的内联版本，随主题色着色。 */
function MountainMoon() {
  return (
    <svg
      className="home-art"
      viewBox="0 30 340 185"
      aria-hidden="true"
      focusable="false"
    >
      <circle cx="212" cy="70" r="35" fill="currentColor" opacity=".1" />
      <path
        d="M15 175 Q70 83 132 157 Q196 75 263 160 Q308 119 340 161 L340 210 L15 210Z"
        fill="currentColor"
        stroke="none"
        opacity=".06"
      />
      <g fill="none" stroke="currentColor" vectorEffect="non-scaling-stroke">
        <path
          d="M0 187 C68 188 77 122 127 137 S196 211 244 156 S293 138 340 166"
          strokeWidth="1.2"
          opacity=".5"
          vectorEffect="non-scaling-stroke"
        />
        <path
          d="M30 200 C84 194 95 162 151 176 S232 187 277 171 S311 178 340 178"
          strokeWidth="1"
          opacity=".34"
          vectorEffect="non-scaling-stroke"
        />
        <path
          d="M87 194 Q112 201 143 197 M166 202 Q203 207 249 198"
          strokeWidth="1"
          opacity=".38"
          vectorEffect="non-scaling-stroke"
        />
        <path
          d="M180 75q6-6 12 0q7-5 14 0"
          strokeWidth="1.2"
          opacity=".6"
          vectorEffect="non-scaling-stroke"
        />
      </g>
    </svg>
  );
}
/** 工作台标题：按资料库时区问候，并概括今天的行动。 */
function Greeting({
  summary,
  actions,
}: {
  summary?: ActionSummary;
  actions: ReactNode;
}) {
  const { data } = useLibrary();
  const zone = data?.preferences.timezone;
  const [clock, tick] = useState(() => Date.now());
  useEffect(() => {
    const id = setInterval(() => tick(Date.now()), 60000);
    return () => clearInterval(id);
  }, []);
  const day = today(zone, new Date(clock));
  const hour = hourIn(zone, clock);
  const greeting = greetings.find(([until]) => hour < until)?.[1] ?? "你好";
  const weekday = "日一二三四五六"[new Date(day + "T00:00:00Z").getUTCDay()];
  const brief = !summary
    ? ""
    : summary.total
      ? `今天还有 ${summary.total} 项行动` +
        (summary.overdue ? `，其中 ${summary.overdue} 项已逾期。` : "。")
      : summary.done
        ? `今天的 ${summary.done} 项行动都已完成。`
        : "今天没有安排的行动。";
  return (
    <div className="page-head home-head">
      <div className="home-hello">
        <p className="home-date">
          {Number(day.slice(5, 7))}月{Number(day.slice(8))}日 星期{weekday} · 第{" "}
          {isoWeek(day)} 周
        </p>
        <h1>
          <span className="sr">工作台 · </span>
          {greeting}
        </h1>
        <p className="home-brief" aria-live="polite">
          {brief}
        </p>
      </div>
      <MountainMoon />
      {actions}
    </div>
  );
}
export function Home() {
  const { data } = useLibrary();
  const [result, setResult] = useState<HomeData>();
  const [error, setError] = useState("");
  const [stamp, setStamp] = useState("");
  const [attempt, retry] = useState(0);
  const version = data!.listingGeneration;
  useEffect(() => {
    if (demoMode || !version) return;
    let active = true;
    setError("");

    void readHome()
      .then((r) => {
        if (active) {
          setResult(r);
          setStamp(new Date().toLocaleString("zh-CN"));
        }
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [version, attempt]);
  if (!demoMode && version)
    return (
      <>
        {error && (
          <p role="alert">
            {error} {stamp && "显示上次读取结果 " + stamp}{" "}
            <button onClick={() => retry((a) => a + 1)}>重新读取</button>
          </p>
        )}
        <HomeContent
          dashboard={result}
          notice={!!error ? "未能读取工作台" : "正在读取工作台…"}
        />
      </>
    );
  const recent = data!.notes
    .filter((n) => !n.archivedAt)
    .sort(
      (a, b) =>
        b.updatedAt.localeCompare(a.updatedAt) || a.id.localeCompare(b.id),
    );
  const pinned = recent.filter((n) => n.pinned);
  return (
    <HomeContent
      dashboard={{
        recent: recent.slice(0, 6),
        pinned: pinned.slice(0, 6),
        totals: demoMode
          ? {
              recent: recent.length,
              pinned: pinned.length,
              inbox: recent.filter((n) => n.section === "inbox").length,
            }
          : undefined,
      }}
      notice="仅显示本机缓存，完整数量待联网核对"
    />
  );
}
export function HomeContent({
  dashboard,
  notice,
}: {
  dashboard?: HomeData;
  notice: string;
}) {
  const shell = useOutletContext<{
    createNote: () => Promise<void>;
    creating: boolean;
  }>();
  const navigate = useNavigate();
  const [draft, adjust] = useState<string[]>();
  const [summary, summarize] = useState<ActionSummary>();
  const [tab, setTab] = useState<"recent" | "pinned">("recent");
  const tabs = useRef<HTMLDivElement>(null);
  const cards: Record<string, string> = {
    actions: "今日行动",
    notes: "最近笔记与置顶",
    ...(capabilities()?.capture_enabled ? { capture: "速记" } : {}),
    ...(capabilities()?.reports_enabled ? { rhythm: "本周节奏" } : {}),
    ...(capabilities()?.inline_todos_enabled ? { inline: "文内待办" } : {}),
    inbox: "待整理笔记",
  };
  const layoutKey = "home-layout." + libraryScope();
  const [layout, arrange] = useState<string[]>(() => {
    try {
      const saved = JSON.parse(localStorage.getItem(layoutKey) || "null");
      if (Array.isArray(saved))
        return [...new Set(saved.filter((k) => typeof k === "string"))];
    } catch {
      /* 存储不可用时采用默认布局 */
    }
    return Object.keys(cards);
  });
  const available = (id: string) => Object.hasOwn(cards, id);
  const visible = layout.filter(available);
  const checked = draft?.filter(available) || [];
  function move(id: string, by: number) {
    if (!draft) return;
    const other = checked[checked.indexOf(id) + by];
    if (!other) return;
    const next = [...draft];
    next[draft.indexOf(id)] = other;
    next[draft.indexOf(other)] = id;
    adjust(next);
  }
  function update(items: string[]) {
    arrange(items);
    try {
      localStorage.setItem(layoutKey, JSON.stringify(items));
    } catch {
      /* 仅当前页有效 */
    }
  }
  const totals = dashboard?.totals;
  const notes = (
    <section key="notes" className="notes-panel glass">
      <div className="panel-head">
        <div className="home-card-title">
          <CardIcon name="book" tone="violet" />
          <div
            className="tabs"
            role="tablist"
            aria-label="首页笔记视图"
            ref={tabs}
            onKeyDown={(e) => {
              if (["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) {
                e.preventDefault();
                const buttons =
                  tabs.current!.querySelectorAll<HTMLButtonElement>(
                    "[role=tab]",
                  );
                const i =
                  e.key === "Home"
                    ? 0
                    : e.key === "End"
                      ? 1
                      : document.activeElement === buttons[0]
                        ? 1
                        : 0;
                buttons[i].focus();
                setTab(i === 0 ? "recent" : "pinned");
              }
            }}
          >
            {(["recent", "pinned"] as const).map((t, i) => (
              <button
                className="tab"
                key={t}
                id={`tab-${t}`}
                role="tab"
                aria-selected={tab === t}
                aria-controls="notes-body"
                tabIndex={tab === t ? 0 : -1}
                onClick={() => setTab(t)}
              >
                {i ? "置顶" : "最近笔记"}
                <small>{totals?.[t] ?? "—"}</small>
              </button>
            ))}
          </div>
        </div>
        <Link to="/library">
          查看全部 <Icon name="arrow" />
        </Link>
      </div>
      <div
        id="notes-body"
        className="note-list"
        role="tabpanel"
        tabIndex={0}
        aria-labelledby={`tab-${tab}`}
      >
        {!totals && <p role="status">{notice}</p>}
        {dashboard &&
          (["recent", "pinned"] as const).map((key) => (
            <div hidden={tab !== key} key={key} data-home-list={key}>
              <NoteList
                compact
                notes={dashboard[key]}
                empty={
                  !totals
                    ? notice
                    : key === "pinned"
                      ? "还没有置顶笔记"
                      : "还没有笔记"
                }
              />
              {key === "recent" && totals?.recent === 0 && (
                <button
                  className="secondary"
                  disabled={shell?.creating}
                  onClick={() => void shell?.createNote()}
                >
                  <Icon name="plus" />
                  写第一篇笔记
                </button>
              )}
            </div>
          ))}
      </div>
    </section>
  );
  function card(id: string) {
    return id === "notes" ? (
      notes
    ) : id === "actions" ? (
      <Actions key={id} compact onSummary={summarize} />
    ) : id === "capture" ? (
      <CaptureCard key={id} />
    ) : id === "rhythm" ? (
      <WeekRhythm key={id} />
    ) : id === "inline" ? (
      <InlineTodos key={id} compact />
    ) : (
      <Link key={id} className="home-inbox glass" to="/inbox">
        <CardIcon name="inbox" tone="slate" />
        <strong>待整理笔记</strong>
        <span>{totals ? totals.inbox + " 篇" : notice}</span>
        <Icon name="arrow" />
      </Link>
    );
  }
  // 两列分别向下排列，避免短卡被同一行的长列表撑高。
  const splitAt = visible.length >= 4 ? 2 : 1;
  return (
    <div className="home-board">
      <Greeting
        summary={visible.includes("actions") ? summary : undefined}
        actions={
          <div className="action-row">
            {capabilities()?.reports_enabled && (
              <Link className="text-button" to="/reports">
                <Icon name="chart" />
                报表
              </Link>
            )}
            <button
              type="button"
              className="text-button"
              aria-label="调整工作台"
              onClick={() => adjust(layout)}
            >
              <Icon name="sliders" />
              自定义
            </button>
          </div>
        }
      />
      {capabilities()?.period_enabled && visible.length > 0 && <WeekStrip />}
      {visible.length ? (
        <div className="home-columns">
          <div className="home-stack">
            {visible.slice(0, splitAt).map(card)}
          </div>
          {visible.length > splitAt && (
            <div className="home-stack">{visible.slice(splitAt).map(card)}</div>
          )}
        </div>
      ) : (
        <section className="glass home-blank">
          <h2>工作台已清空</h2>
          <div className="task-tools">
            <button className="secondary" onClick={() => navigate("/search")}>
              搜索
            </button>
            <button
              className="primary"
              disabled={shell?.creating}
              onClick={() => void shell?.createNote()}
            >
              新建笔记
            </button>
            <button
              className="text-button"
              onClick={() => update(Object.keys(cards))}
            >
              恢复默认布局
            </button>
          </div>
        </section>
      )}
      {draft && (
        <Modal
          title="调整工作台"
          onClose={() => adjust(undefined)}
          footer={
            <>
              <button
                className="text-button"
                onClick={() => adjust(Object.keys(cards))}
              >
                恢复默认布局
              </button>
              <button className="secondary" onClick={() => adjust(undefined)}>
                取消
              </button>
              <button
                className="primary"
                onClick={() => {
                  update(draft);
                  adjust(undefined);
                }}
              >
                完成
              </button>
            </>
          }
        >
          <div className="home-arrange">
            {[
              ...checked,
              ...Object.keys(cards).filter((id) => !checked.includes(id)),
            ].map((id) => (
              <div key={id}>
                <label className="checkline">
                  <input
                    type="checkbox"
                    checked={checked.includes(id)}
                    onChange={(e) =>
                      adjust(
                        e.target.checked
                          ? [...draft, id]
                          : draft.filter((k) => k !== id),
                      )
                    }
                  />
                  {cards[id]}
                </label>
                {checked.includes(id) && (
                  <>
                    <button
                      className="icon-btn"
                      aria-label={"上移" + cards[id]}
                      disabled={checked[0] === id}
                      onClick={() => move(id, -1)}
                    >
                      <Icon name="up" />
                    </button>
                    <button
                      className="icon-btn"
                      aria-label={"下移" + cards[id]}
                      disabled={checked.at(-1) === id}
                      onClick={() => move(id, 1)}
                    >
                      <Icon name="down" />
                    </button>
                  </>
                )}
              </div>
            ))}
          </div>
          <Link className="home-features" to="/settings/features">
            按需开启功能 <Icon name="arrow" />
          </Link>
        </Modal>
      )}
    </div>
  );
}

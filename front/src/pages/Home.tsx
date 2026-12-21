import { WeekStrip } from "../components/WeekStrip";
import { Actions } from "../components/Actions";
import { CaptureCard, InlineTodos } from "../captures";
import {
  capabilities,
  libraryScope,
  readHome,
  type HomeData,
} from "../data/server";
import { demoMode } from "../data/repository";
import { useState, useRef, useEffect } from "react";
import { Link, useNavigate, useOutletContext } from "react-router-dom";
import { useLibrary } from "../data/context";

import { NoteList } from "../components/NoteList";
import { Icon, Modal } from "../components/Primitives";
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
  const [tab, setTab] = useState<"recent" | "pinned">("recent");
  const tabs = useRef<HTMLDivElement>(null);
  const cards: Record<string, string> = {
    actions: "今日行动",
    notes: "最近笔记与置顶",
    ...(capabilities()?.capture_enabled ? { capture: "速记" } : {}),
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
        <div
          className="tabs"
          role="tablist"
          aria-label="首页笔记视图"
          ref={tabs}
          onKeyDown={(e) => {
            if (["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) {
              e.preventDefault();
              const buttons =
                tabs.current!.querySelectorAll<HTMLButtonElement>("[role=tab]");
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
      <Actions key={id} compact />
    ) : id === "capture" ? (
      <CaptureCard key={id} />
    ) : id === "inline" ? (
      <InlineTodos key={id} compact />
    ) : (
      <Link key={id} className="home-inbox glass" to="/inbox">
        <Icon name="inbox" />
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
      <div className="page-head home-head">
        <h1>工作台</h1>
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
      </div>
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

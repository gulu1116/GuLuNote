import { WeekStrip } from "../components/WeekStrip";
import { Actions } from "../components/Actions";
import { CaptureCard, InlineTodos } from "../captures";
import { capabilities, libraryScope } from "../data/server";
import { readHome, type HomeData } from "../data/server";
import { demoMode } from "../data/repository";
import { useState, useRef, useEffect } from "react";
import { useNavigate, useOutletContext } from "react-router-dom";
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
  const [adjusting, adjust] = useState(false);
  const [tab, setTab] = useState<"recent" | "pinned">("recent");
  const tabs = useRef<HTMLDivElement>(null);
  const cards: Record<string, string> = {
    notes: "最近写下和置顶",
    actions: "今日行动",
    inbox: "待整理笔记",
    ...(capabilities()?.capture_enabled ? { capture: "未处理速记" } : {}),
    ...(capabilities()?.inline_todos_enabled ? { inline: "文内待办" } : {}),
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
  const visible = layout.filter((id) => Object.hasOwn(cards, id));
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
    <section className="notes-panel glass">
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
              {i ? "置顶" : "最近写下"}
              <small>{totals?.[t] ?? "—"}</small>
            </button>
          ))}
        </div>
        <button className="text-button" onClick={() => navigate("/library")}>
          查看全部 <Icon name="arrow" />
        </button>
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
                notes={dashboard[key]}
                empty={
                  !totals
                    ? notice
                    : key === "pinned"
                      ? "还没有置顶笔记"
                      : "还没有笔记。先写一篇，再慢慢归类。"
                }
              />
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
      <section key={id} className="task-card glass action-summary">
        <div className="card-title">
          <h2>待整理笔记</h2>
          <small>{totals?.inbox ?? "—"} 篇</small>
        </div>
        {!totals && <p>{notice}</p>}
        <button className="task-footer" onClick={() => navigate("/inbox")}>
          进入待整理 <Icon name="arrow" />
        </button>
      </section>
    );
  }
  return (
    <>
      <div className="page-head home-head">
        <div>
          <h1>工作台</h1>
        </div>
        <div className="action-row">
          {capabilities()?.reports_enabled && (
            <button
              className="text-button"
              onClick={() => navigate("/reports")}
            >
              <Icon name="chart" />
              报表
            </button>
          )}
          <button
            type="button"
            className="text-button"
            onClick={() => adjust(true)}
          >
            <Icon name="settings" />
            调整工作台
          </button>
        </div>
      </div>
      {capabilities()?.period_enabled && visible.length > 0 && <WeekStrip />}
      <div className="home-grid dashboard-cards">
        {visible.length ? (
          visible.map((id) => <div key={id}>{card(id)}</div>)
        ) : (
          <section className="glass action-summary">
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
      </div>
      {adjusting && (
        <Modal title="调整工作台" onClose={() => adjust(false)}>
          {[
            ...visible,
            ...Object.keys(cards).filter((id) => !visible.includes(id)),
          ].map((id) => (
            <div key={id} className="action-toolbar">
              <label className="checkline">
                <input
                  type="checkbox"
                  checked={layout.includes(id)}
                  onChange={() =>
                    update(
                      layout.includes(id)
                        ? layout.filter((k) => k !== id)
                        : [...layout, id],
                    )
                  }
                />
                {cards[id]}
              </label>
              <button
                className="text-button"
                aria-label={"上移" + cards[id]}
                disabled={visible.indexOf(id) <= 0}
                onClick={() => {
                  const next = layout.filter((k) => k !== id);
                  next.splice(
                    next.indexOf(visible[visible.indexOf(id) - 1]),
                    0,
                    id,
                  );
                  update(next);
                }}
              >
                上移
              </button>
            </div>
          ))}
          <div className="action-row">
            <button
              className="text-button"
              onClick={() => navigate("/settings/features")}
            >
              按需开启功能 <Icon name="arrow" />
            </button>
            <button
              className="secondary"
              onClick={() => update(Object.keys(cards))}
            >
              恢复默认布局
            </button>
            <button className="primary" onClick={() => adjust(false)}>
              完成
            </button>
          </div>
        </Modal>
      )}
    </>
  );
}

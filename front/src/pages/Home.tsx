import { Actions } from "../components/Actions";
import { CaptureCard, InlineTodos } from "../captures";
import { capabilities } from "../data/server";
import { readHome, type HomeData } from "../data/server";
import { demoMode } from "../data/repository";
import { useState, useRef, useEffect } from "react";
import { useNavigate } from "react-router-dom";
import { useLibrary } from "../data/context";

import { NoteList } from "../components/NoteList";
import { Icon } from "../components/Primitives";
export function Home() {
  const { data } = useLibrary();
  const [result, setResult] = useState<HomeData>();
  const [error, setError] = useState("");
  const [attempt, retry] = useState(0);
  const version = data!.listingGeneration;
  useEffect(() => {
    if (demoMode || !version) return;
    let active = true;
    setError("");

    void readHome()
      .then((r) => {
        if (active) setResult(r);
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
            {error}{" "}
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
  const { data } = useLibrary();
  const navigate = useNavigate();
  const [tab, setTab] = useState<"recent" | "pinned">("recent");
  const tabs = useRef<HTMLDivElement>(null);
  const cards = {
    actions: "今日行动",
    inbox: "待整理笔记",
    ...(capabilities()?.capture_enabled ? { capture: "未处理速记" } : {}),
    ...(capabilities()?.inline_todos_enabled ? { inline: "文内待办" } : {}),
  };
  const [layout, arrange] = useState<string[]>(
    () =>
      JSON.parse(localStorage.getItem("home-layout") || "null") ??
      Object.keys(cards),
  );
  function update(items: string[]) {
    arrange(items);
    localStorage.setItem("home-layout", JSON.stringify(items));
  }
  const totals = dashboard?.totals;
  return (
    <>
      <div className="page-head">
        <div>
          <h1>工作台</h1>
          <p>最近编辑的笔记和今天的安排</p>
        </div>
      </div>
      <div className="home-grid">
        <section className="notes-panel glass">
          <div className="panel-head">
            <div
              className="tabs"
              role="tablist"
              aria-label="首页笔记视图"
              ref={tabs}
              onKeyDown={(e) => {
                if (
                  ["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)
                ) {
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
            <button
              className="text-button"
              onClick={() => navigate("/library")}
            >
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
        <div className="side-stack">
          <details className="action-summary glass">
            <summary>调整工作台</summary>
            {Object.entries(cards).map(([id, label]) => (
              <div key={id} className="action-toolbar">
                <label>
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
                  {label}
                </label>
                <button
                  className="text-button"
                  disabled={layout.indexOf(id) <= 0}
                  onClick={() => {
                    const next = layout.filter((k) => k !== id);
                    next.splice(layout.indexOf(id) - 1, 0, id);
                    update(next);
                  }}
                >
                  上移
                </button>
              </div>
            ))}
            <button
              className="secondary"
              onClick={() => update(Object.keys(cards))}
            >
              恢复默认布局
            </button>
          </details>
          {layout
            .filter((id) => id in cards)
            .map((id) =>
              id === "actions" ? (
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
                  <button
                    className="task-footer"
                    onClick={() => navigate("/inbox")}
                  >
                    进入待整理 <Icon name="arrow" />
                  </button>
                </section>
              ),
            )}
        </div>
      </div>
    </>
  );
}

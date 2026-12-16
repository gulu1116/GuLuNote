import { FirstSource, MoreTasks } from "../components/TaskSources";
import { taskKey } from "../data/tasks";
import { useState, useRef } from "react";
import { useNavigate } from "react-router-dom";
import { useLibrary } from "../data/context";
import { today } from "../data/types";
import { taskPeriod, taskInView } from "../lib/domain";

import { NoteList } from "../components/NoteList";
import { Icon } from "../components/Primitives";
export function Home() {
  const { data, run } = useLibrary();
  const navigate = useNavigate();
  const [tab, setTab] = useState<"recent" | "pinned">("recent");
  const tabs = useRef<HTMLDivElement>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const d = data!;
  const pending = d.tasks.filter((t) => !t.done),
    daily = d.tasks.filter(
      (t) =>
        !t.done &&
        taskInView(
          t,
          "day",
          today(d.preferences.timezone),
          today(d.preferences.timezone),
        ),
    ),
    long = pending.filter((t) => t.period === "none");
  const notes = [...d.notes]
    .filter((n) => !n.archivedAt && (tab === "recent" || n.pinned))
    .sort((a, b) => b.updatedAt.localeCompare(a.updatedAt))
    .slice(0, 5);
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
                  {i === 1 && (
                    <small>
                      {d.notes.filter((n) => n.pinned && !n.archivedAt).length}
                    </small>
                  )}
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
            <NoteList
              notes={notes}
              empty={
                tab === "pinned"
                  ? "还没有置顶笔记"
                  : "还没有笔记。先写一篇，再慢慢归类。"
              }
            />
          </div>
        </section>
        <div className="side-stack">
          <section className="task-card glass">
            <div className="card-title">
              <h2>今日小事</h2>
              <small>
                {new Date().toLocaleDateString("zh-CN", {
                  month: "long",
                  day: "numeric",
                })}
              </small>
            </div>
            <div className="task-inner">
              {daily.length ? (
                daily.slice(0, 3).map((t) => (
                  <div
                    className={`task-item ${t.done ? "done" : ""}`}
                    key={taskKey(t)}
                  >
                    <button
                      className="check"
                      disabled={!!busy}
                      aria-label={`${t.done ? "撤销完成" : "完成"}：${t.title}`}
                      aria-pressed={t.done}
                      onClick={async () => {
                        setBusy(t.id);
                        try {
                          await run({
                            type: "task.complete",
                            task: t,
                            completed: !t.done,
                          });
                        } catch {
                        } finally {
                          setBusy(null);
                        }
                      }}
                    >
                      {t.done && <Icon name="check" />}
                    </button>
                    <div className="task-body">
                      <button
                        className="text-button"
                        onClick={() => navigate("/planner?task=" + t.id)}
                      >
                        {t.title}
                      </button>
                      <FirstSource task={t} />
                      <small>
                        今天{t.description && ` · ${t.description}`}
                      </small>
                    </div>
                  </div>
                ))
              ) : (
                <p className="pending-copy" style={{ paddingTop: 12 }}>
                  {d.taskCursor
                    ? "已加载的事项中没有今日安排。"
                    : "今天还没有安排。"}
                </p>
              )}
            </div>
            <button
              className="task-footer"
              onClick={() => navigate("/planner?view=day")}
            >
              查看今天 <Icon name="arrow" />
            </button>
            <MoreTasks />
          </section>
          <section className="task-card glass">
            {pending.length > 0 ? (
              <>
                <div className="card-title">
                  <h2>待办事项</h2>
                  <small>
                    {d.taskCursor && "已加载 "}
                    {long.length || pending.length} 件
                  </small>
                </div>
                <p className="pending-copy">
                  {long.length ? (
                    <>
                      有些事还没有定下日子，
                      <br />
                      可以慢慢安排。
                    </>
                  ) : (
                    "还有未完成事项，可以进入全部查看。"
                  )}
                </p>
                {long.slice(0, 2).map((t) => (
                  <div className="pending-row" key={taskKey(t)}>
                    {t.title}
                    <small>{taskPeriod(t)}</small>
                    <FirstSource task={t} />
                  </div>
                ))}
                <button
                  className="task-footer"
                  onClick={() => navigate("/planner?view=all")}
                >
                  查看待办 <Icon name="arrow" />
                </button>
              </>
            ) : (
              <>
                <div className="card-title">
                  <h2>待整理</h2>
                  <small>
                    {d.notes.filter((n) => n.section === "inbox").length} 篇
                  </small>
                </div>
                <p className="pending-copy">
                  {d.notes.some((n) => n.section === "inbox")
                    ? "这些笔记还未归类。"
                    : "暂时没有待整理笔记。"}
                </p>
                <button
                  className="task-footer"
                  onClick={() => navigate("/inbox")}
                >
                  进入待整理 <Icon name="arrow" />
                </button>
              </>
            )}
          </section>
        </div>
      </div>
    </>
  );
}

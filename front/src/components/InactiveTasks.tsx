import { useState, useEffect } from "react";
import { useLibrary } from "../data/context";
import { api } from "../data/session";
import { readTask, taskKey } from "../data/tasks";
import type { Task } from "../data/types";
export function InactiveTasks({
  trash = false,
  query = "",
}: {
  trash?: boolean;
  query?: string;
}) {
  const { data, runTask } = useLibrary();
  const [rows, show] = useState<Task[]>(),
    [error, fail] = useState(""),
    [busy, wait] = useState(false);
  useEffect(() => {
    let live = true;
    async function read() {
      const rows: Task[] = [];
      let cursor = "";
      do {
        const r = await api(
          "/tasks?limit=100&state=" +
            (trash ? "trash" : "cancelled") +
            (cursor ? "&cursor=" + encodeURIComponent(cursor) : ""),
        );
        rows.push(...r.items.map(readTask));
        cursor = r.next_cursor;
      } while (cursor && live);
      if (live) {
        show(rows);
        fail("");
      }
    }
    void read().catch((e) => live && fail(e.message));
    return () => {
      live = false;
    };
  }, [data?.tasks, trash]);
  const matches = rows?.filter((t) =>
    t.title.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase()),
  );
  if (trash && matches && !matches.length && !error) return null;
  return (
    <section className="task-group">
      <h3>
        {trash ? "回收的任务" : "已取消事项"} · {matches?.length ?? "…"}
      </h3>
      {trash && !!matches?.length && (
        <small>任务不受笔记清理期限影响，恢复后不补发提醒。</small>
      )}
      {!trash && matches && !matches.length && !error && (
        <p className="inline-note">
          {query ? "没有匹配的事项" : "暂无已取消事项"}
        </p>
      )}
      {error && <p role="alert">{error}</p>}
      {matches?.map((t) => (
        <div key={taskKey(t)} className="planner-item">
          <div className="task-main">
            {t.title}
            <small> {t.cancelReason || t.completedAt || ""}</small>
          </div>
          <button
            className="secondary"
            disabled={busy}
            onClick={async () => {
              wait(true);
              try {
                await runTask({
                  type: "task.transition",
                  task: t,
                  action: trash ? "restore" : "reopen",
                });
                show((existing) => existing?.filter((x) => x.id !== t.id));
              } catch (e) {
                fail((e as Error).message);
              } finally {
                wait(false);
              }
            }}
          >
            {trash ? "恢复任务" : "重开为待处理"}
          </button>
        </div>
      ))}
    </section>
  );
}

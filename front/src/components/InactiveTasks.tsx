import { secondaryButton } from "./buttons";
import { useState, useEffect } from "react";
import { useSubmission } from "../hooks/submission";
import { useLibrary } from "../data/context";
import { api } from "../data/session";
import { readTask, taskKey } from "../data/tasks";
import type { Task } from "../data/types";
export function InactiveTasks({
  trash = false,
  query,
}: {
  trash?: boolean;
  query: string;
}) {
  const { data, runTask } = useLibrary();
  const [rows, show] = useState<Task[]>();
  const { busy, error, setError, submit } = useSubmission({ clearOnStart: false });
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
        setError("");
      }
    }
    void read().catch((e) => live && setError(e.message));
    return () => {
      live = false;
    };
  }, [data?.tasks, trash]);
  const term = query.trim().toLocaleLowerCase();
  const matches = term ? rows?.filter((t) => t.title.toLocaleLowerCase().includes(term)) : rows;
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
          {secondaryButton(
            trash ? "恢复任务" : "重开为待处理",
            () =>
              submit(
                () =>
                  runTask({
                    type: "task.transition",
                    task: t,
                    action: trash ? "restore" : "reopen",
                  }),
                () =>
                  show((existing) => existing?.filter((x) => x.id !== t.id)),
              ),
            busy,
          )}
        </div>
      ))}
    </section>
  );
}

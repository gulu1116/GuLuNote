import { useEffect, useRef, useState } from "react";
import { useTaskQuery } from "../hooks/task-query";
import { useLibrary } from "../data/context";
import { api, libraryScope } from "../data/session";
import { readTask } from "../data/tasks";
import { sameScope } from "../data/operations";
import type { Task } from "../data/types";

type Window = { key: string; items: Task[]; total: number; next?: string };
// 清单的筛选条件必须在分页前执行。共享首屏可能没有当天命中的旧任务。
export function useTaskWindow(
  view: string,
  date: string,
  query: string,
  priority: string,
  enabled: boolean,
  showDone: boolean,
) {
  const { data, accessDenied, mode } = useLibrary();
  const [window, set] = useState<Window>();
  const { loading, error, fail, version, refresh, invalidate, run } = useTaskQuery();
  const active = enabled && mode === "api" && !accessDenied;
  const params = new URLSearchParams({
    view: view === "long" ? "none" : view,
    anchor_date: date,
    q: query.trim(),
    limit: "100",
  });
  if (!showDone) params.set("completed", "false");
  if (priority) params.set("priority", priority);
  const key = JSON.stringify([
    libraryScope(),
    data?.preferences.timezone,
    params.toString(),
  ]);
  const expanded = useRef({ key, size: 0 });
  const result = active && window?.key === key ? window : undefined;
  const load = (next?: string) =>
    run(next, async (current) => {
      const wanted = expanded.current.key === key ? expanded.current.size : 0;
      const items: Task[] = [];
      let total, after = next;
      do {
        if (after) params.set("cursor", after);
        const page = await api("/tasks?" + params);
        if (!current()) return;
        const rows: Task[] = page.items.map(readTask);
        if (rows.some((t) => !sameScope(data?.taskScope, t.scope)))
          throw Error("知识库已变化，请刷新后再试。");
        items.push(...rows);
        total ??= page.total;
        after = page.next_cursor;
      } while (!next && after && items.length < wanted);
      const loaded = next && result ? [...result.items, ...items] : items;
      expanded.current = { key, size: loaded.length };
      set({
        key,
        items: loaded,
        total,
        next: after,
      });
      fail("");
    });
  useEffect(() => {
    if (active) void load();
    else set(undefined);
    return invalidate;
  }, [key, data?.tasks, active, version]);
  const controls = active && (
    <div className="inline-note">
      {error && (
        <p role="alert">
          {error} {result ? "保留上次结果" : "仅显示本机缓存"}{" "}
          <button className="text-button" onClick={refresh}>
            重试
          </button>
        </p>
      )}
      {loading && <span role="status">正在更新…</span>}
      {result?.next && (
        <button
          className="text-button"
          disabled={loading}
          onClick={() => void load(result.next)}
        >
          已加载 {result.items.length} / {result.total}，加载更多
        </button>
      )}
    </div>
  );
  return { result, controls, active };
}

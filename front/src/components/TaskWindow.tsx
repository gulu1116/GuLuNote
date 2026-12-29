import { useEffect, useRef, useState } from "react";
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
  showDone = true,
) {
  const { data, accessDenied, mode } = useLibrary();
  const [window, set] = useState<Window>();
  const [loading, wait] = useState(false),
    [error, fail] = useState("");
  const [attempt, retry] = useState(0),
    serial = useRef(0);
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
  async function load(next?: string) {
    const id = ++serial.current;
    wait(true);
    if (next) params.set("cursor", next);
    try {
      const page = await api("/tasks?" + params);
      if (serial.current !== id) return;
      const items: Task[] = page.items.map(readTask);
      if (items.some((t) => !sameScope(data?.taskScope, t.scope)))
        throw Error("知识库已变化，请刷新后再试。");
      let after = page.next_cursor;
      const wanted = expanded.current.key === key ? expanded.current.size : 0;
      while (!next && after && items.length < wanted) {
        params.set("cursor", after);
        const more = await api("/tasks?" + params);
        if (serial.current !== id) return;
        const rows: Task[] = more.items.map(readTask);
        if (rows.some((t) => !sameScope(data?.taskScope, t.scope)))
          throw Error("知识库已变化，请刷新后再试。");
        items.push(...rows);
        after = more.next_cursor;
      }
      const loaded = next && result ? [...result.items, ...items] : items;
      expanded.current = { key, size: loaded.length };
      set({
        key,
        items: loaded,
        total: page.total,
        next: after,
      });
      fail("");
    } catch (e) {
      if (serial.current !== id) return;
      if (next && (e as { status?: number }).status === 409) {
        retry((n) => n + 1);
        return;
      }
      fail((e as Error).message);
    } finally {
      if (serial.current === id) wait(false);
    }
  }
  useEffect(() => {
    if (active) void load();
    else set(undefined);
    return () => {
      serial.current++;
    };
  }, [key, data?.tasks, active, attempt]);
  const controls = active && (
    <div className="inline-note">
      {error && (
        <p role="alert">
          {error} {result ? "保留上次结果" : "仅显示本机缓存"}{" "}
          <button className="text-button" onClick={() => retry((n) => n + 1)}>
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

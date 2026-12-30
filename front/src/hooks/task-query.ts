import { useMemo, useRef, useState } from "react";
import type { Task } from "../data/types";
import { normalizeTask } from "../lib/task-time";

export function useLocalTasks(tasks: Task[] | undefined, zone: string) {
  return useMemo(
    () => tasks?.map((t) => normalizeTask(t, zone)) ?? [],
    [tasks, zone],
  );
}

// 任务清单、今日行动和日历都保留上次结果。续页的游标冲突触发首屏重读。
export function useTaskQuery() {
  const generation = useRef(0);
  const [loading, wait] = useState(false);
  const [error, fail] = useState("");
  const [version, bump] = useState(0);
  const refresh = () => bump((n) => n + 1);
  const invalidate = () => {
    generation.current++;
  };

  async function run(
    cursor: string | undefined,
    fetch: (current: () => boolean) => Promise<void>,
  ) {
    const id = ++generation.current;
    const current = () => id === generation.current;
    wait(true);
    try {
      await fetch(current);
    } catch (e) {
      if (!current()) return;
      if (cursor && (e as { status?: number }).status === 409) refresh();
      else fail((e as Error).message);
    } finally {
      if (current()) wait(false);
    }
  }

  return { loading, error, fail, version, refresh, invalidate, run };
}

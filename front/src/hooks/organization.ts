import { useEffect, useMemo, useState } from "react";
import { useLibrary } from "../data/context";
import { api } from "../data/session";
import { noteHeaders } from "../data/listing";
import type { Note } from "../data/types";
import { batchesPath } from "../data/requests";
import {
  organizationState,
  type Batch,
  type BatchHistory,
} from "../data/organization";

// 选择全部匹配时，部分笔记不在当前分页。只补标题、标签和目录，不下载正文。
export function useOrganizationNotes(ids: string[]) {
  const { data } = useLibrary();
  const [additional, setAdditional] = useState<Note[]>([]);
  const [error, setError] = useState("");
  const known = useMemo(
    () => new Map(data!.notes.map((n) => [n.id, n])),
    [data!.notes],
  );
  const missing = ids.filter((id) => !known.has(id)).join(",");
  useEffect(() => {
    let active = true;
    setError("");
    setAdditional([]);
    if (missing)
      void noteHeaders(missing.split(","))
        .then((rows) => {
          if (active) setAdditional(rows);
        })
        .catch((e) => {
          if (active) setError(e.message);
        });
    return () => {
      active = false;
    };
  }, [missing]);
  return {
    notes: useMemo(
      () => new Map([...additional.map((n) => [n.id, n] as const), ...known]),
      [known, additional],
    ),
    error,
  };
}

export function useOrganizationBatches(batchKey: string, submitting: boolean) {
  const [history, setHistory] = useState<BatchHistory>();
  const [groups, setGroups] = useState<Batch[]>([]);
  const [error, setError] = useState("");
  const [attempt, retry] = useState(0);
  const refresh = () => retry((n) => n + 1);
  useEffect(() => {
    window.addEventListener("gulunote:organization", refresh);
    return () => window.removeEventListener("gulunote:organization", refresh);
  }, []);
  useEffect(() => {
    if (submitting) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    const ids = [...new Set(batchKey.split(",").filter(Boolean))];
    setError("");
    const finished = new Map<string, Batch>();
    async function poll(first = false) {
      try {
        if (first) {
          const list = await api<BatchHistory>(batchesPath);
          if (!active) return;
          setHistory(list);
          if (!list.batch_limit)
            throw Error("整理服务版本已变化，请更新服务后重试。");
        }
        const next: Batch[] = [];
        for (const id of ids) {
          const group =
            finished.get(id) ??
            (await api<Batch>(batchesPath + "/" + encodeURIComponent(id)));
          if (!active) return;
          next.push(group);
          if (
            !group.items.some((item) => organizationState(item) === "running")
          )
            finished.set(id, group);
        }
        setGroups(next);
        if (finished.size < ids.length) timer = setTimeout(poll, 1500);
      } catch (e) {
        if (active) setError((e as Error).message);
      }
    }
    void poll(true);
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [batchKey, attempt, submitting]);
  const items = useMemo(() => {
    const ids = new Set(batchKey.split(","));
    return groups.filter((g) => ids.has(g.id)).flatMap((g) => g.items);
  }, [groups, batchKey]);
  return { items, history, error, refresh };
}

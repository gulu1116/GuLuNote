import { notesById } from "../lib/domain";
import { indexById } from "../lib/group-by";
import { observeResult } from "../lib/observe";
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

// 提交前默认全选，审核建议默认不选。保留当前筛选范围以外的选择。
export function useOrganizationChecks(initial: boolean) {
  const [changed, setChanged] = useState(() => new Set<string>());
  function check(ids: string[], checked: boolean) {
    setChanged((old) => {
      const next = new Set(old);
      for (const id of ids)
        if (checked === initial) next.delete(id);
        else next.add(id);
      return next;
    });
  }
  return {
    isChecked: (id: string) => changed.has(id) !== initial,
    check,
    hasChanges: !!changed.size,
    clear: () => setChanged(new Set()),
  };
}

// 选择全部匹配时，部分笔记不在当前分页。只补标题、标签和目录，不下载正文。
export function useOrganizationNotes(ids: string[]) {
  const { data } = useLibrary();
  const [additional, setAdditional] = useState<Note[]>();
  const [error, setError] = useState("");
  const known = notesById(data!.notes);
  const missing = ids.filter((id) => !known.has(id)).join(",");
  useEffect(() => {
    setError("");
    setAdditional(undefined);
    if (!missing) return;
    return observeResult(noteHeaders(missing.split(",")), setAdditional, (e) =>
      setError(e.message),
    );
  }, [missing]);
  return {
    notes: useMemo(
      () => (additional?.length ? indexById(additional, data!.notes) : known),
      [known, additional, data!.notes],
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
  const ids = useMemo(
    () => new Set(batchKey.split(",").filter(Boolean)),
    [batchKey],
  );
  useEffect(() => {
    window.addEventListener("gulunote:organization", refresh);
    return () => window.removeEventListener("gulunote:organization", refresh);
  }, []);
  useEffect(() => {
    if (submitting) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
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
        if (finished.size < ids.size) timer = setTimeout(poll, 1500);
      } catch (e) {
        if (active) setError((e as Error).message);
      }
    }
    void poll(true);
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [ids, attempt, submitting]);
  const items = useMemo(
    () => groups.filter((g) => ids.has(g.id)).flatMap((g) => g.items),
    [groups, ids],
  );
  return { items, history, error, refresh };
}

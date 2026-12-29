import { useLatest } from "./latest";
import { useEffect, useRef, useState } from "react";
import { api, write } from "../data/session";
import { uid } from "../data/types";
import { type AnalysisResult } from "../lib/analysis";

export type AnalysisSelection = { folder: string; tags: string[] };
export type SelectionDraft = { selection: AnalysisSelection; revision: string };

export function savedSelection(
  value: Partial<AnalysisSelection>,
): AnalysisSelection {
  return { folder: value.folder ?? "", tags: value.tags ?? [] };
}

export function suggestedSelection(result: AnalysisResult): AnalysisSelection {
  const output = result.result_json;
  return {
    folder:
      output?.folder_candidates[0]?.folder_id ||
      (output?.new_folder_proposals?.length ? "new:0" : ""),
    tags: [],
  };
}
type Pending = {
  selection: AnalysisSelection;
  expected_revision: string;
  operation_id: string;
};
export function useAnalysisSelection(
  result: AnalysisResult,
  onChange: (v: AnalysisSelection) => void,
  draft?: SelectionDraft | null,
) {
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const revision = useRef("0"),
    queue = useRef(Promise.resolve());
  const latest = useLatest(onChange);
  const key = `gulunote.selection.${result.id}`;
  const persist = (pending: Pending) => {
    setSaving(true);
    queue.current = queue.current
      .catch(() => {})
      .then(async () => {
        try {
          const response = await write(
            `/ai/analyses/${result.id}/selection`,
            pending,
            "PUT",
            undefined,
            true,
          );
          revision.current = response.revision;
          if (localStorage.getItem(key) === JSON.stringify(pending))
            localStorage.removeItem(key);
          setError("");
        } catch (e) {
          setError((e as Error).message);
          throw e;
        } finally {
          setSaving(false);
        }
      });
    void queue.current.catch(() => {});
  };
  useEffect(() => {
    let active = true;
    const load =
      draft === undefined
        ? api(`/ai/analyses/${result.id}/selection`)
        : Promise.resolve(draft ?? { revision: "0", selection: null });
    load
      .then((r) => {
        if (!active) return;
        revision.current = r.revision;
        const pending = JSON.parse(
          localStorage.getItem(key) || "null",
        ) as Pending | null;
        if (pending) {
          latest.current(savedSelection(pending.selection));
          persist(pending);
        } else
          latest.current(
            r.selection
              ? savedSelection(r.selection)
              : suggestedSelection(result),
          );
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [result.id]);
  const change = (selection: AnalysisSelection) => {
    latest.current(selection);
    const pending = {
      selection,
      expected_revision: revision.current,
      operation_id: uid(),
    };
    try {
      localStorage.setItem(key, JSON.stringify(pending));
    } catch {
      setError("浏览器未能保存草稿，请等待服务器保存完成");
    }
    // Serialize rapid changes; the next operation uses the preceding acknowledgement.
    queue.current = queue.current
      .catch(() => {})
      .then(() => {
        pending.expected_revision = revision.current;
        localStorage.setItem(key, JSON.stringify(pending));
      });
    persist(pending);
  };
  return { change, saving, error };
}

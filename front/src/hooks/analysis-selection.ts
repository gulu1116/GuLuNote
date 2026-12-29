import { observeResult } from "../lib/observe";
import { useLatest } from "./latest";
import { useEffect, useRef, useState } from "react";
import { api, write } from "../data/session";
import { uid } from "../data/types";
import type {
  AnalysisResult,
  AnalysisSelection,
  SelectionDraft,
} from "../lib/analysis";

export function savedSelection(
  value: Partial<AnalysisSelection>,
): AnalysisSelection {
  return { folder: value.folder ?? "", tags: value.tags ?? [] };
}

export function suggestedSelection(
  result: AnalysisResult,
  existingTags?: string[],
): AnalysisSelection {
  const output = result.result_json;
  return {
    folder:
      output?.folder_candidates[0]?.folder_id ||
      (output?.new_folder_proposals?.length ? "new:0" : ""),
    tags:
      existingTags && output
        ? output.tag_suggestions.filter((t) => !existingTags.includes(t))
        : [],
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
    const load =
      draft === undefined
        ? api(`/ai/analyses/${result.id}/selection`)
        : Promise.resolve(draft ?? { revision: "0", selection: null });
    return observeResult(
      load,
      (r) => {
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
      },
      (e) => setError(e.message),
    );
  }, [result.id]);
  const change = (selection: AnalysisSelection) => {
    latest.current(selection);
    const pending = {
      selection,
      expected_revision: revision.current,
      operation_id: uid(),
    };
    let stored: string | null = null;
    try {
      const value = JSON.stringify(pending);
      localStorage.setItem(key, value);
      stored = value;
    } catch {
      setError("浏览器未能保存草稿，请等待服务器保存完成");
    }
    // Serialize rapid changes; the next operation uses the preceding acknowledgement.
    queue.current = queue.current
      .catch(() => {})
      .then(() => {
        pending.expected_revision = revision.current;
        // An intervening edit (including another tab) owns its own recovery copy.
        if (localStorage.getItem(key) === stored)
          localStorage.setItem(key, JSON.stringify(pending));
      });
    persist(pending);
  };
  return { change, saving, error };
}

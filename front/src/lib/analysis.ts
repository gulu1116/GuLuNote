import type { AIRequest } from "./providers";
import { pollStatus } from "./observe";
import { originalProof } from "./scope-preview";
import { savePendingEditor } from "../data/pending-editor";
import { uid } from "../data/types";
import { useCallback, useEffect, useState } from "react";
import { api, write } from "../data/session";

export const analysisNotice =
  "分析时会向所选模型发送已保存的笔记标题、正文和候选目录路径。确认建议后才会移动笔记或更改标签。";

export type AnalysisSelection = { folder: string; tags: string[] };
export type SelectionDraft = { selection: AnalysisSelection; revision: string };
export type Suggestion = AnalysisSelection & { result: AnalysisResult };

type FolderProposal = {
  parent_id: string;
  segments: string[];
  reason: string;
};
export type AnalysisResult = AIRequest & {
  progress_current?: number;
  progress_total?: number;
  analysis: {
    note_id: string;
    source_revision: string;
    tree_revision: string;
    content_hash: string;
    state: string;
  };
  result_json: {
    summary: string;
    keywords: string[];
    tag_suggestions: string[];
    folder_candidates: { folder_id: string; reason: string }[];
    new_folder_proposals?: FolderProposal[];
    folder_context?: { folder_id: string; path: string[] }[];
    coverage?: {
      complete: boolean;
      read_characters: number;
      total_characters: number;
    };
    action_items?: import("../components/AnalysisActions").ActionItem[];
    mock?: boolean;
  } | null;
};
type AnalysisState = {
  current: AnalysisResult | null;
  active: AnalysisResult | null;
  latest_success: AnalysisResult | null;
};

const noAnalysis: AnalysisState = {
  current: null,
  active: null,
  latest_success: null,
};

export function useNoteAnalysis(noteId: string) {
  const [{ current, active, latest_success }, setState] = useState(noAnalysis);
  const [loadError, setError] = useState("");
  const load = useCallback(
    () => api<AnalysisState>(`/notes/${noteId}/ai-state`),
    [noteId],
  );
  const refresh = useCallback(async () => {
    setState(await load());
    setError("");
  }, [load]);
  useEffect(() => {
    setState(noAnalysis);
    return pollStatus(load, setState, setError, 1500);
  }, [load]);
  return { current, active, result: latest_success, refresh, loadError };
}

function application(result: AnalysisResult, folder: string, tags: string[]) {
  const output = result.result_json;
  if (!output) throw Error("分析结果不可用");
  return {
    source_revision: result.analysis.source_revision,
    tree_revision: result.analysis.tree_revision,
    content_hash: result.analysis.content_hash,
    tag_names: tags,
    ...(folder.startsWith("custom:")
      ? { ...JSON.parse(folder.slice(7)), manual_selection: true }
      : folder.startsWith("new:")
        ? {
            new_folder_proposal:
              output.new_folder_proposals![Number(folder.slice(4))],
          }
        : folder
          ? { folder_id: folder }
          : {}),
  };
}

export async function applyAnalysis(
  result: AnalysisResult,
  folder: string,
  tags: string[],
) {
  await savePendingEditor(result.analysis.note_id);
  const payload = application(result, folder, tags);
  const key = `gulunote.apply.${result.id}.${JSON.stringify(payload)}`;
  const response = await submitApplication(key, (operation_id) =>
    write(`/ai/analyses/${result.id}/apply`, {
      ...payload,
      ...originalProof(result.apply_origin),
      operation_id,
    }),
  );
  window.dispatchEvent(new Event("gulunote:organization"));
  return response;
}

export async function applySuggestions(choices: Suggestion[]) {
  const entries = choices.map(({ result, folder, tags }) => ({
    result,
    payload: application(result, folder, tags),
  }));
  for (const { result } of entries)
    await savePendingEditor(result.analysis.note_id);
  const key =
    "gulunote.apply.group." +
    JSON.stringify(entries.map(({ result, payload }) => [result.id, payload]));
  return submitApplication<{
    items: Record<string, { applied?: boolean; error?: string }>;
  }>(key, (operation_id) =>
    write("/ai/organization/apply", {
      operation_id,
      items: Object.fromEntries(
        entries.map(({ result, payload }) => [
          result.id,
          { ...payload, ...originalProof(result.apply_origin), operation_id },
        ]),
      ),
    }),
  );
}

async function submitApplication<T>(
  key: string,
  send: (id: string) => Promise<T>,
) {
  const operation = sessionStorage.getItem(key) || uid();
  sessionStorage.setItem(key, operation);
  const clear = () => {
    if (sessionStorage.getItem(key) === operation) sessionStorage.removeItem(key);
  };
  try {
    const response = await send(operation);
    clear();
    return response;
  } catch (e) {
    if (
      (e as { status?: number }).status &&
      (e as { status: number }).status < 500
    )
      clear();
    throw e;
  }
}

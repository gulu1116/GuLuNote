import type { EditGrant } from "../data/operations";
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
export type AnalysisResult = {
  apply_origin?: EditGrant;
  id: string;
  state: string;
  created_at: string;
  phase?: string;
  error?: string;
  progress_current?: number;
  progress_total?: number;
  provider_snapshot?: {
    display_name: string;
    model: string;
    agent_mode: boolean;
  };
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
      parts: number;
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

export function useNoteAnalysis(noteId: string) {
  const [state, setState] = useState<AnalysisState>({
    current: null,
    active: null,
    latest_success: null,
  });
  const [error, setError] = useState("");
  const refresh = useCallback(async () => {
    const next = await api<AnalysisState>(`/notes/${noteId}/ai-state`);
    setState(next);
    setError("");
    return next;
  }, [noteId]);
  useEffect(() => {
    setState({ current: null, active: null, latest_success: null });
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    const load = async () => {
      try {
        const next = await api<AnalysisState>(`/notes/${noteId}/ai-state`);
        if (active) {
          setState(next);
          setError("");
        }
      } catch (e) {
        if (active) setError((e as Error).message);
      } finally {
        if (active) timer = setTimeout(load, 1500);
      }
    };
    void load();
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [noteId]);
  return { ...state, result: state.latest_success, refresh, loadError: error };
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
  try {
    const response = await send(operation);
    sessionStorage.removeItem(key);
    return response;
  } catch (e) {
    if (
      (e as { status?: number }).status &&
      (e as { status: number }).status < 500
    )
      sessionStorage.removeItem(key);
    throw e;
  }
}

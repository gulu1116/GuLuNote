import { useCallback, useEffect, useState } from "react";
import { api } from "../data/server";

export type FolderProposal = {
  parent_id: string;
  segments: string[];
  reason: string;
};
export type AnalysisResult = {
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

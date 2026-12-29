import { libraryScope } from "./session";

// Per-history-entry view state. Keep private filters in memory, out of URLs and storage.
export type WorkspacePosition = {
  top: number;
  library?: {
    scope: string;
    tag: string;
    sort: string;
    compact: boolean;
    limit: number;
  };
};

export type Workspace = {
  start?: string;
  last?: string;
  planner?: boolean;
  knowledge?: boolean;
  actions?: string[];
  hiddenNav?: string[];
  hiddenTree?: Record<string, string[]>;
  toolTab?: "动作" | "收藏";
  foldedTools?: string[];
  recent?: boolean;
  opened?: string[];
  shortcut?: string;
  undo?: Partial<Record<"planner" | "knowledge", boolean>>;
};
const key = () => "gulunote.workspace." + libraryScope();
export function workspace(): Workspace {
  try {
    return JSON.parse(localStorage.getItem(key()) || "{}") || {};
  } catch {
    return {};
  }
}

export function remember(change: Workspace) {
  const previous = workspace();
  const next = { ...previous, ...change };
  if (previous.undo && !("undo" in change)) {
    if ("planner" in change) delete previous.undo.planner;
    if ("knowledge" in change) delete previous.undo.knowledge;
  }
  localStorage.setItem(key(), JSON.stringify(next));
  window.dispatchEvent(new Event("gulunote:layout"));
}

export function shortcut(e: KeyboardEvent) {
  if (
    e.isComposing ||
    e.repeat ||
    !(e.ctrlKey || e.metaKey) ||
    !e.shiftKey ||
    e.altKey
  )
    return "";
  const key = e.key.toUpperCase();
  return /^[A-Z]$/.test(key) && !"ABCDGIJKMNOPQRSTUVWXYZ".includes(key)
    ? "Ctrl+Shift+" + key
    : "";
}

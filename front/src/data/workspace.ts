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

export type Workspace = Readonly<{
  start?: string;
  last?: string;
  planner?: boolean;
  knowledge?: boolean;
  actions?: readonly string[];
  hiddenNav?: readonly string[];
  hiddenTree?: Readonly<Record<string, readonly string[]>>;
  toolTab?: "动作" | "收藏";
  foldedTools?: readonly string[];
  recent?: boolean;
  opened?: readonly string[];
  shortcut?: string;
  undo?: Readonly<Partial<Record<"planner" | "knowledge", boolean>>>;
}>;
const key = () => "gulunote.workspace." + libraryScope();
// Read storage even on cache hits so another tab can change or clear this scope.
let cached: { scope: string; raw: string; value: Workspace } | undefined;
export function workspace(): Workspace {
  try {
    const scope = key();
    const raw = localStorage.getItem(scope) || "{}";
    if (cached?.scope !== scope || cached.raw !== raw)
      cached = { scope, raw, value: JSON.parse(raw) || {} };
    return cached.value;
  } catch {
    return {};
  }
}

export function remember(change: Workspace) {
  const next = { ...workspace(), ...change };
  if (next.undo && !("undo" in change) &&
      typeof next.undo === "object" && !Array.isArray(next.undo)) {
    const undo = { ...next.undo };
    if ("planner" in change) delete undo.planner;
    if ("knowledge" in change) delete undo.knowledge;
    next.undo = undo;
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

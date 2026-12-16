import { libraryScope } from "./server";

export type Workspace = {
  start?: string;
  last?: string;
  planner?: boolean;
  knowledge?: boolean;
  actions?: string[];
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

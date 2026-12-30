import type { LibraryScope } from "./operations";
import { libraryScope } from "./session";

// Only move the selected item. Keep other entries in their original order.
export function prependRecent(items: readonly string[], value: string, limit: number) {
  const next = [value];
  for (const item of items) {
    if (next.length === limit) break;
    if (item !== value) next.push(item);
  }
  return next;
}

export function historyKey() {
  return "gulunote.opened." + libraryScope();
}
export function readHistory(key = historyKey()): string[] {
  try {
    const ids = JSON.parse(localStorage.getItem(key) || "[]");
    return Array.isArray(ids) ? ids : [];
  } catch {
    return [];
  }
}
export function rememberNote(id: string) {
  try {
    const key = historyKey();
    if (localStorage.getItem(key + ".paused") !== "yes")
      localStorage.setItem(key, JSON.stringify(prependRecent(readHistory(key), id, 60)));
  } catch {
    /* optional */
  }
}

// 仅记录此标签页本次打开过的 ID，按库与世代隔离。
const recent = new Map<string, string[]>();
type Kind = "task" | "note";
const sourceKey = (kind: Kind, scope?: LibraryScope) =>
  JSON.stringify([kind, scope?.library_id, scope?.library_epoch]);

export function recentTaskSources(kind: Kind, scope?: LibraryScope) {
  return recent.get(sourceKey(kind, scope)) ?? [];
}
export function rememberTaskSource(kind: Kind, scope: LibraryScope | undefined, id: string) {
  const key = sourceKey(kind, scope);
  recent.set(key, prependRecent(recent.get(key) ?? [], id, 30));
}

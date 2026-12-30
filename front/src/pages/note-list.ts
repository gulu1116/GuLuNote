import type { KeyboardEvent } from "react";

// Let native buttons handle Enter and Space. Move focus only within this list.
export function moveNoteFocus(
  event: KeyboardEvent<HTMLElement>,
  selector: string,
  search?: HTMLInputElement | null,
) {
  const target = event.target as HTMLElement;
  if (
    event.nativeEvent.isComposing ||
    event.altKey ||
    event.metaKey ||
    event.ctrlKey ||
    event.shiftKey ||
    !target.matches(selector) ||
    !["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)
  )
    return;
  const rows = Array.from(
    event.currentTarget.querySelectorAll<HTMLElement>(selector),
  );
  const current = rows.indexOf(target);
  if (current < 0) return;
  const next =
    event.key === "Home"
      ? 0
      : event.key === "End"
        ? rows.length - 1
        : current + (event.key === "ArrowDown" ? 1 : -1);
  event.preventDefault();
  const item = next < 0 && search ? search : rows[next];
  if (item) {
    item.focus({ preventScroll: true });
    item.scrollIntoView({ block: "nearest" });
  }
}

export type NoteSelection = {
  ids: string[];
  revisions: Record<string, string>;
  selectionId?: string;
  anchor?: string;
};

// A server selection fixes the revisions for *all* matches. Deselecting a row
// does not remove it from that snapshot, and rechecking must not refresh it.
export function toggleSelection(
  rows: { id: string; revision: string | number }[],
  current: NoteSelection,
  id: string,
  range: boolean,
) {
  const end = rows.findIndex((note) => note.id === id);
  if (end < 0) return;
  const start =
    range && current.anchor
      ? rows.findIndex((note) => note.id === current.anchor)
      : -1;
  const ids = new Set(current.ids);
  const revisions = current.selectionId
    ? current.revisions
    : { ...current.revisions };
  if (start < 0 && ids.has(id)) ids.delete(id);
  else {
    const items =
      start < 0
        ? [rows[end]]
        : rows.slice(Math.min(start, end), Math.max(start, end) + 1);
    for (const note of items) {
      if (current.selectionId && !Object.hasOwn(revisions, note.id)) return;
      if (!current.selectionId && !ids.has(note.id))
        revisions[note.id] = String(note.revision);
      ids.add(note.id);
    }
  }
  return {
    ...current,
    ids: [...ids],
    revisions,
    anchor: start < 0 ? id : current.anchor,
  };
}

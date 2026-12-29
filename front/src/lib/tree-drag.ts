import type { Note } from "../data/types";

export const treeDragType = "application/x-gulunote-tree";

export function startTreeDrag(
  transfer: DataTransfer,
  item: Note | string,
  dragNote?: React.RefObject<Note | undefined>,
) {
  const folder = typeof item === "string";
  // Keep the displayed revision in this window. Only the identity goes on the drag payload.
  if (dragNote) dragNote.current = folder ? undefined : item;
  const payload = folder
    ? { kind: "folder", id: item }
    : { kind: "note", id: item.id };
  transfer.setData(treeDragType, JSON.stringify(payload));
  transfer.effectAllowed = "move";
}

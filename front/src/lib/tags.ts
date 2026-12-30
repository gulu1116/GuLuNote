import type { Note } from "../data/types";

export function noteTags(notes: readonly Pick<Note, "tags">[]) {
  const tags = new Set<string>();
  for (const note of notes) for (const tag of note.tags) tags.add(tag);
  return [...tags];
}

export function addTag(current: string[], name: string) {
  return [...new Set([...current, name])];
}

// Preserve candidate order and duplicates. IDs are aligned with the original names.
export function missingTag(current: readonly string[]) {
  const names = new Set(current);
  return (name: string) => !names.has(name);
}

export function tagChanges(note: Pick<Note, "tagIds" | "tags">, next: string[]) {
  if (!note.tagIds || note.tagIds.length !== note.tags.length)
    throw Error("请重新读取标签");
  const removed = missingTag(next);
  return {
    remove_tag_ids: note.tagIds.filter((_, i) => removed(note.tags[i])),
    new_tag_names: next.filter(missingTag(note.tags)),
  };
}

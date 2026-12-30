import { api, write } from "./session";

export type SmartFilters = {
  section?: string;
  folder_id?: string;
  tag?: string;
  days?: number;
  pending_task?: boolean;
};
export type Collection = {
  id: string;
  name: string;
  filters_json: SmartFilters;
  revision: string;
};
export type Match = { id: string; title: string; updated_at: string };
type Listing = { items: Collection[] };

export function listCollections() {
  return api<Listing>("/ai/collections");
}

export function requireCollection(
  { items }: Listing,
  id: string,
  missing: string,
) {
  const collection = id && items.find((item) => item.id === id);
  if (!collection) throw Error(missing);
  return collection;
}

export function matchNotes(
  filters: SmartFilters,
): Promise<{ items: Match[]; note_ids: string[] }> {
  return write("/ai/collections/preview", { filters });
}

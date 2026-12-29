// Retain both first-seen key order and the original order within each group.
export function groupBy<T, K>(rows: readonly T[], keyOf: (row: T) => K) {
  const groups = new Map<K, T[]>();
  for (const row of rows) {
    const key = keyOf(row);
    const group = groups.get(key);
    if (group) group.push(row);
    else groups.set(key, [row]);
  }
  return groups;
}

type Identified = { id: string };

// Duplicate IDs keep the first position and the most recent value.
export function indexById<T extends Identified>(...pages: (readonly T[])[]) {
  const index = new Map<string, T>();
  for (const page of pages) for (const item of page) index.set(item.id, item);
  return index;
}

export function idSet(rows: readonly Identified[]) {
  const ids = new Set<string>();
  for (const row of rows) ids.add(row.id);
  return ids;
}

// Only drop overlaps with the other page. Preserve order and duplicates within a page.
export function withoutExisting<T extends Identified>(
  page: readonly T[],
  existing: readonly Identified[],
) {
  const seen = idSet(existing);
  return page.filter((row) => !seen.has(row.id));
}

export function ensureGroup<K, T>(groups: Map<K, T[]>, key: K) {
  let items = groups.get(key);
  if (!items) {
    items = [];
    groups.set(key, items);
  }
  return items;
}

// Retain both first-seen key order and the original order within each group.
export function groupBy<T, K>(rows: readonly T[], keyOf: (row: T) => K) {
  const groups = new Map<K, T[]>();
  for (const row of rows) ensureGroup(groups, keyOf(row)).push(row);
  return groups;
}

type Identified = { id: string };

// Store positions only. A replaced or reordered row must always be read from this snapshot.
const positions = new WeakMap<readonly Identified[], Map<string, number>>();
export function findById<T extends Identified>(
  rows: readonly T[],
  id: string | null,
) {
  if (id === null) return;
  let index = positions.get(rows);
  if (!index) {
    index = new Map();
    for (let i = 0; i < rows.length; i++) index.set(rows[i].id, i);
    // A reordered duplicate can still have the same ID at the old position.
    if (index.size !== rows.length) index.clear();
    positions.set(rows, index);
  }
  const item = rows[index.get(id) ?? -1];
  return item?.id === id ? item : rows.find((f) => f.id === id);
}

// Duplicate IDs keep the first position and the most recent value.
export function indexById<T extends Identified>(...pages: (readonly T[])[]) {
  const index = new Map<string, T>();
  for (const page of pages) for (const item of page) index.set(item.id, item);
  return index;
}

export function idSet(...pages: (readonly Identified[])[]) {
  const ids = new Set<string>();
  for (const page of pages) for (const row of page) ids.add(row.id);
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

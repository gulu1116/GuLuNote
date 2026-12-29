import { idSet } from "./group-by";
import { type KnowledgeCard, type KnowledgeSource } from "./knowledge";
import { type LibraryData, uid } from "../data/types";
type Visible = Pick<LibraryData, "notes" | "tasks" | "assets" | "taskCursor">;
// Each reload can cover several cached filters. Share only the indexes this
// snapshot actually needs and never carry visibility over to the next one.
function checkSources(data: Visible, persist = false) {
  let notes: Set<string> | undefined,
    tasks: Set<string> | undefined,
    assets: Set<string> | undefined;
  const unavailable = (s: KnowledgeSource) => {
    if (s.note_id && !(notes ??= idSet(data.notes)).has(s.note_id)) return true;
    // 缺页时展示仍遮蔽未核实来源，避免把暂时缺页固化为永久删除。
    if (s.kind === "task" && !(persist && data.taskCursor))
      return !(tasks ??= idSet(data.tasks)).has(s.id);
    return s.kind === "pdf" && !(assets ??= idSet(data.assets)).has(s.id);
  };
  return (card: KnowledgeCard) => redactCard(card, unavailable);
}

export function sanitizeCards(cards: KnowledgeCard[], data: Visible) {
  return cards.map(checkSources(data));
}

type Version = NonNullable<KnowledgeCard["history"]>[number];
type CachedSource = KnowledgeSource & { missingRead?: string };

function redactCard(
  c: KnowledgeCard,
  unavailable: (
    s: KnowledgeSource,
    version?: Version,
  ) => boolean | string | undefined,
) {
  function redact(s: CachedSource, version?: Version) {
    const loss = unavailable(s, version);
    if (!loss) return s;
    return {
      ...s,
      status: "missing" as const,
      missingRead: typeof loss === "string" ? loss : s.missingRead,
      excerpt: "",
      current_excerpt: "",
      current_title: undefined,
      current_path: [],
      path: [],
      title: "来源不可用",
    };
  }
  const history = c.history?.map((h) => {
    const sources = h.sources.map((s) => redact(s, h));
    return sources.some((s, i) => s !== h.sources[i])
      ? { ...h, body: "", sources }
      : h;
  });
  const sources = c.sources.map((s) => redact(s));
  if (!sources.some((s, i) => s !== c.sources[i]))
    return history?.some((h, i) => h !== c.history![i]) ? { ...c, history } : c;
  return {
    ...c,
    title: c.kind === "study" ? "来源不可用的回顾卡" : c.title,
    state: "missing" as const,
    body: "",
    payload: {
      user_notes: c.payload.user_notes,
      paused: c.payload.paused,
      due_date: c.payload.due_date,
      interval: c.payload.interval,
      scope_ref: c.payload.scope_ref,
    },
    history,
    sources,
    tasks: c.tasks?.filter(
      (task) =>
        !sources.some(
          (source) =>
            source.kind === "task" &&
            source.id === task.id &&
            source.status === "missing",
        ),
    ),
  };
}

export function sanitizeKnowledgeCache(data: Visible, epoch: string) {
  const check = checkSources(data, true);
  updateCaches(epoch, (cards) => cards.map(check));
}

// Keep only source identities for failed writes, never the rejected text.
// These guards survive route changes within this document.
const unpersisted = new Map<string, Set<string>>();
// Old project history omits request_id. The immutable revision within this
// card identifies the saved version independently of the current request.
const present = (value: unknown) =>
  typeof value === "string" && value.length > 0;
function identity(
  card: KnowledgeCard,
  source: KnowledgeSource,
  version?: Version,
) {
  if (
    !present(card.id) ||
    !["project", "study", "summary"].includes(card.kind) ||
    !present(source.id) ||
    !present(source.content_hash) ||
    !Number.isSafeInteger(source.source_revision) ||
    (source.source_revision ?? 0) <= 0
  )
    return;
  if (
    version
      ? card.kind !== "project" ||
        !present(version.revision) ||
        !present(version.updated_at)
      : !present(card.request_id)
  )
    return;
  if (source.kind === "task" || source.kind === "project") {
    if (source.note_id !== null) return;
  } else if (source.kind === "note") {
    if (source.note_id !== source.id) return;
  } else if (source.kind !== "pdf" || !present(source.note_id)) return;
  return JSON.stringify([
    card.kind,
    card.id,
    version
      ? ["version", version.revision, version.updated_at]
      : ["request", card.request_id],
    source.kind,
    source.id,
    source.note_id,
    source.source_revision,
    source.content_hash,
  ]);
}

function mask(
  cards: KnowledgeCard[],
  missing: Set<string> | Map<string, string>,
) {
  const lookup = (id: string) =>
    missing instanceof Map ? missing.get(id) : missing.has(id);
  return cards.map((card) =>
    redactCard(card, (source, version) => {
      const id = identity(card, source, version);
      if (!id) return false;
      const direct = lookup(id);
      if (direct || version || card.kind !== "project") return direct;
      // Another filter may already list this exact snapshot in history.
      const archived = identity(card, source, card);
      return archived && lookup(archived);
    }),
  );
}

export function cachedCards(key: string, data: Visible) {
  const cards = JSON.parse(localStorage.getItem(key) || "[]");
  const missing = unpersisted.get(key);
  return sanitizeCards(missing ? mask(cards, missing) : cards, data);
}

export function saveCards(key: string, cards: KnowledgeCard[]) {
  const raw = JSON.stringify(cards);
  localStorage.setItem(key, raw);
  if (localStorage.getItem(key) !== raw) return false;
  unpersisted.delete(key);
  return true;
}

function visitMissing(
  cards: KnowledgeCard[],
  visit: (id: string, source: CachedSource) => void,
) {
  for (const card of cards) {
    const collect = (sources: KnowledgeSource[], version?: Version) => {
      for (const source of sources) {
        if (source.status !== "missing") continue;
        const id = identity(card, source, version);
        if (id) visit(id, source);
      }
    };
    collect(card.sources);
    for (const version of card.history ?? []) collect(version.sources, version);
  }
}

// Only locally stamped losses can supersede an outstanding page read.
function observations(
  epoch: string,
  visit: (key: string, marker: string) => void,
) {
  updateCaches(epoch, (cards) => {
    visitMissing(cards, (id, source) => {
      if (source.missingRead) visit(id, source.missingRead);
    });
    return cards;
  });
}

export function beginCardRead(epoch: string) {
  const known = new Set<string>();
  observations(epoch, (_, marker) => known.add(marker));
  return (items: KnowledgeCard[]) => {
    const later = new Map<string, string>();
    observations(epoch, (id, marker) => {
      if (!known.has(marker)) later.set(id, marker);
    });
    const missing = new Map<string, string>();
    visitMissing(items, (id) => missing.set(id, uid()));
    if (missing.size && epoch) {
      updateCaches(
        epoch,
        (cards) => mask(cards, missing),
        (key) => {
          const pending = unpersisted.get(key) ?? new Set<string>();
          for (const id of missing.keys()) pending.add(id);
          unpersisted.set(key, pending);
        },
      );
    }
    for (const [id, mark] of later) if (!missing.has(id)) missing.set(id, mark);
    return missing.size ? mask(items, missing) : items;
  };
}

function updateCaches(
  epoch: string,
  update: (cards: KnowledgeCard[]) => KnowledgeCard[],
  failed?: (key: string) => void,
) {
  try {
    for (let i = 0; i < localStorage.length; i++) {
      const key = localStorage.key(i);
      if (!key?.startsWith("gulunote.cards." + epoch + ".")) continue;
      try {
        const cards: KnowledgeCard[] = JSON.parse(
          localStorage.getItem(key) || "[]",
        );
        const updated = update(cards);
        if (updated !== cards && updated.some((card, index) => card !== cards[index])) {
          const raw = JSON.stringify(updated);
          localStorage.setItem(key, raw);
          if (failed && localStorage.getItem(key) !== raw) failed(key);
        }
      } catch {
        failed?.(key);
        // A damaged entry should not prevent masking another filter.
      }
    }
  } catch {
    /* Storage may be disabled. */
  }
}

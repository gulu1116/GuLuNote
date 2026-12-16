import { type KnowledgeCard, type KnowledgeSource } from "./knowledge";
import { type LibraryData } from "../data/types";
type Visible = Pick<LibraryData, "notes" | "tasks" | "assets" | "taskCursor">;
export function sanitizeCards(cards: KnowledgeCard[], data: Visible) {
  return redactCards(cards, data, false);
}
function redactCards(cards: KnowledgeCard[], data: Visible, persist = false) {
  const ids = new Set(data.notes.map((n) => n.id)),
    tasks = new Set(data.tasks.map((t) => t.id)),
    assets = new Set(data.assets.map((a) => a.id));
  const unavailable = (s: KnowledgeSource) =>
    !!(s.note_id && !ids.has(s.note_id)) ||
    // 缺页时展示仍遮蔽未核实来源，避免把暂时缺页固化为永久删除。
    (s.kind === "task" && !tasks.has(s.id) && !(persist && data.taskCursor)) ||
    (s.kind === "pdf" && !assets.has(s.id));
  return cards.map((c) => redactCard(c, unavailable, true));
}

function redactCard(
  c: KnowledgeCard,
  unavailable: (s: KnowledgeSource) => boolean,
  includeHistory = false,
) {
  const redact = (s: KnowledgeSource) =>
    unavailable(s)
      ? {
          ...s,
          status: "missing" as const,
          excerpt: "",
          current_excerpt: "",
          current_title: undefined,
          current_path: [],
          path: [],
          title: "来源不可用",
        }
      : s;
  const history = !includeHistory
    ? c.history
    : c.history?.map((h) => ({
        ...h,
        body: h.sources.some(unavailable) ? "" : h.body,
        sources: h.sources.map(redact),
      }));
  if (!c.sources.some(unavailable))
    return includeHistory ? { ...c, history } : c;
  const sources = c.sources.map(redact);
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
  updateCaches(epoch, (cards) => redactCards(cards, data, true));
}

// Keep only source identities for failed writes, never the rejected text.
// These guards survive route changes within this document.
const unpersisted = new Map<string, Set<string>>();
const identity = (card: KnowledgeCard, source: KnowledgeSource) =>
  JSON.stringify([
    card.kind,
    card.id,
    card.request_id,
    source.kind,
    source.id,
    source.note_id,
    source.source_revision,
    source.content_hash,
  ]);

function mask(cards: KnowledgeCard[], missing: Set<string>) {
  return cards.map((c) => redactCard(c, (s) => missing.has(identity(c, s))));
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

// Only a missing source in a current response can revoke its cached copies.
// A project history entry has no request_id on the wire, so do not infer a match.
export function applyMissingSources(items: KnowledgeCard[], epoch: string) {
  const missing = new Set<string>();
  for (const card of items) {
    if (!card.id || !card.request_id) continue;
    for (const source of card.sources)
      if (source.id && source.kind && source.status === "missing")
        missing.add(identity(card, source));
  }
  if (!missing.size || !epoch) return;
  updateCaches(
    epoch,
    (cards) => mask(cards, missing),
    (key) => {
      const pending = unpersisted.get(key) ?? new Set<string>();
      for (const id of missing) pending.add(id);
      unpersisted.set(key, pending);
    },
  );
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
        if (updated.some((card, index) => card !== cards[index])) {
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

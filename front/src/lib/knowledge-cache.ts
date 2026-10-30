import { type KnowledgeCard } from "./knowledge";
import { type LibraryData } from "../data/types";
type Visible = Pick<LibraryData, "notes" | "tasks" | "assets">;
export function sanitizeCards(cards: KnowledgeCard[], data: Visible) {
  const ids = new Set(data.notes.map((n) => n.id)),
    tasks = new Set(data.tasks.map((t) => t.id)),
    assets = new Set(data.assets.map((a) => a.id));
  const unavailable = (s: KnowledgeCard["sources"][number]) =>
    !!(s.note_id && !ids.has(s.note_id)) ||
    (s.kind === "task" && !tasks.has(s.id)) ||
    (s.kind === "pdf" && !assets.has(s.id));
  const redact = (s: KnowledgeCard["sources"][number]) =>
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
  return cards.map((c) => {
    const history = c.history?.map((h) => ({
      ...h,
      body: h.sources.some(unavailable) ? "" : h.body,
      sources: h.sources.map(redact),
    }));
    if (!c.sources.some(unavailable)) return { ...c, history };
    return {
      ...c,
      title: c.kind === "study" ? "来源不可用的回顾卡" : c.title,
      state: "missing" as const,
      body: "",
      payload: {
        user_notes: c.payload.user_notes,
        paused: c.payload.paused,
        due_date: c.payload.due_date,
      },
      history,
      sources: c.sources.map(redact),
    };
  });
}
export function sanitizeKnowledgeCache(data: Visible, epoch: string) {
  try {
    for (let i = 0; i < localStorage.length; i++) {
      const key = localStorage.key(i);
      if (key?.startsWith("gulunote.cards." + epoch + "."))
        localStorage.setItem(
          key,
          JSON.stringify(
            sanitizeCards(JSON.parse(localStorage.getItem(key) || "[]"), data),
          ),
        );
    }
  } catch {
    /* The source state is always checked again by the server on edits. */
  }
}

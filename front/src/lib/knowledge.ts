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
export type KnowledgeSource = {
  id: string;
  note_id: string | null;
  kind: "note" | "pdf" | "task" | "project";
  status: "current" | "changed" | "missing";
  title: string;
  excerpt: string;
  current_excerpt: string;
  source_revision?: number;
  content_hash?: string;
  current_title?: string;
  metadata_changed?: boolean;
};
export type KnowledgeCard = {
  id: string;
  kind: "project" | "study" | "summary";
  title: string;
  body: string;
  note_id?: string;
  request_id: string;
  revision: string;
  state: "current" | "changed" | "missing";
  scope_json: Record<string, unknown>;
  updated_at: string;
  tasks: { id: string; title: string; done: boolean }[];
  scope_warning?: string;
  history?: {
    revision: string;
    updated_at: string;
    body: string;
    sources: KnowledgeSource[];
  }[];
  sources: KnowledgeSource[];
  payload: {
    user_notes?: string;
    paused?: boolean;
    due_date?: string;
    interval?: number;
    question?: string;
    answer?: string;
    scope_ref?: Record<string, string>;
  };
};

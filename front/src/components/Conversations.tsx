import { useEffect, useRef, useState } from "react";
import { api, write } from "../data/server";
import { conversationGroup, conversationPurposes } from "../lib/conversations";
import { useLibrary } from "../data/context";
import { type Provider } from "../lib/providers";
import { ErrorMessage, Icon, Modal } from "./Primitives";

export type Conversation = {
  mode?: "basic" | "agent";
  workflow?: import("../data/types").QuestionOptions["workflow"];
  id: string;
  title: string;
  scope: {
    kind: string;
    folder_id?: string;
    section_id?: string;
    note_ids?: string[];
    include_archived?: boolean;
    include_tasks?: boolean;
    include_global?: boolean;
    pdf_asset_ids?: string[];
    task_ids?: string[];
    project_ids?: string[];
    pdf_pages?: Record<string, number[]>;
    collection_id?: string;
  };
  provider_name?: string;
  model?: string;
  provider_id: string;
  provider_revision: string;
  updated_at: string;
  count: number;
};
export function Conversations({
  current,
  busy,
  version,
  onSelect,
  onNew,
  onRename,
}: {
  current: string;
  busy: boolean;
  version: string;
  onSelect: (c: Conversation) => void;
  onNew?: () => void;
  onRename: (id: string, title: string) => void;
}) {
  const { data } = useLibrary();
  const [items, setItems] = useState<Conversation[]>([]);
  const [providers, setProviders] = useState<Provider[]>([]);
  const [query, setQuery] = useState("");
  const [purpose, setPurpose] = useState("");
  const [account, setAccount] = useState("");
  const [editing, setEditing] = useState<Conversation | null>(null);
  const [title, setTitle] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [next, setNext] = useState<number | null>(null);
  const [refresh, setRefresh] = useState(0);
  const generation = useRef(0);
  const load = async (offset = 0, run = generation.current) => {
    setLoading(true);
    try {
      const params = new URLSearchParams({
        q: query.trim(),
        workflow: purpose,
        provider_id: account,
        offset: String(offset),
      });
      const r = await api<{
        items: Conversation[];
        next_offset: number | null;
      }>("/ai/sessions?" + params);
      if (run !== generation.current) return;
      setItems((old) =>
        offset
          ? [...old, ...r.items.filter((c) => !old.some((o) => o.id === c.id))]
          : r.items,
      );
      const selected = r.items.find((c) => c.id === current);
      if (selected) onRename(selected.id, selected.title);
      setNext(r.next_offset);
      setError("");
    } catch (e) {
      if (run === generation.current) setError((e as Error).message);
    } finally {
      if (run === generation.current) setLoading(false);
    }
  };
  useEffect(() => {
    const run = ++generation.current;
    const timer = setTimeout(() => void load(0, run), 180);
    return () => {
      clearTimeout(timer);
      generation.current++;
    };
  }, [query, purpose, account, version, current, refresh]);
  useEffect(() => {
    let active = true;
    void api<{ items: Provider[] }>("/providers")
      .then((r) => {
        if (active) setProviders(r.items);
      })
      .catch(() => {});
    const focus = () => setRefresh((v) => v + 1);
    window.addEventListener("focus", focus);
    return () => {
      active = false;
      window.removeEventListener("focus", focus);
    };
  }, []);
  const groups = new Map<string, Conversation[]>();
  for (const c of items) {
    const key = conversationGroup(
      c.updated_at,
      data!.preferences.timezone || "Asia/Shanghai",
    );
    groups.set(key, [...(groups.get(key) || []), c]);
  }
  return (
    <div className="conversation-sidebar">
      {onNew && (
        <button
          className="primary new-conversation"
          disabled={busy}
          onClick={onNew}
        >
          <Icon name="plus" />
          新对话
        </button>
      )}
      <label className="conversation-search">
        <Icon name="search" />
        <input
          aria-label="查找对话"
          placeholder="搜索对话名称"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
      </label>
      <details className="conversation-filter-panel">
        <summary>
          筛选对话
          {(purpose || account) &&
            " · " + [purpose, account].filter(Boolean).length}
        </summary>
        <div className="conversation-filters">
          <select
            aria-label="对话用途筛选"
            value={purpose}
            onChange={(e) => setPurpose(e.target.value)}
          >
            <option value="">所有用途</option>
            {Object.entries(conversationPurposes).map(([key, label]) => (
              <option value={key} key={key}>
                {label}
              </option>
            ))}
          </select>
          <select
            aria-label="对话账号筛选"
            value={account}
            onChange={(e) => setAccount(e.target.value)}
          >
            <option value="">所有账号</option>
            {providers.map((p) => (
              <option value={p.id} key={p.id}>
                {p.display_name} · {p.model}
              </option>
            ))}
          </select>
        </div>
      </details>
      <ErrorMessage message={error} retry={() => setRefresh((v) => v + 1)} />
      <nav
        className="conversation-list"
        aria-label="历史对话"
        aria-busy={loading}
      >
        {[...groups].map(([label, rows]) => (
          <section className="conversation-group" key={label}>
            <h3>{label}</h3>
            {rows.map((c) => (
              <div
                className={`conversation-link ${current === c.id ? "selected" : ""}`}
                key={c.id}
              >
                <button
                  className="conversation-open"
                  disabled={busy}
                  aria-current={current === c.id ? "page" : undefined}
                  onClick={() => onSelect(c)}
                  title={c.title}
                >
                  <span>{c.title}</span>
                  <small>
                    {c.scope?.include_global && "全局依据 · "}
                    {conversationPurposes[c.workflow || "general"]} · {c.count}{" "}
                    轮
                  </small>
                </button>
                <button
                  className="icon-btn"
                  aria-label={`重命名对话：${c.title}`}
                  disabled={busy}
                  onClick={() => {
                    setEditing(c);
                    setTitle(c.title);
                  }}
                >
                  <Icon name="edit" />
                </button>
              </div>
            ))}
          </section>
        ))}
        {!items.length && (
          <p className="inline-note">
            {loading
              ? "正在读取对话…"
              : query || purpose || account
                ? "没有符合条件的对话。"
                : "发出第一个问题后，对话会保存在这里。"}
          </p>
        )}
        {next !== null && (
          <button
            className="secondary"
            disabled={loading}
            onClick={() => void load(next)}
          >
            {loading ? "正在读取…" : "加载更多对话"}
          </button>
        )}
      </nav>
      <small className="conversation-caption">
        对话保留原来的账号与资料范围
      </small>
      {editing && (
        <Modal
          title="重命名对话"
          onClose={() => {
            if (!saving) setEditing(null);
          }}
        >
          <ErrorMessage message={error} />
          <form
            onSubmit={(e) => {
              e.preventDefault();
              if (!title.trim() || saving) return;
              setSaving(true);
              void write(
                `/ai/sessions/${editing.id}/title`,
                { title: title.trim() },
                "PUT",
              )
                .then(() => {
                  onRename(editing.id, title.trim());
                  setEditing(null);
                  setRefresh((v) => v + 1);
                })
                .catch((e) => setError(e.message))
                .finally(() => setSaving(false));
            }}
          >
            <input
              autoFocus
              className="form-input"
              aria-label="对话名称"
              maxLength={128}
              value={title}
              onChange={(e) => setTitle(e.target.value)}
            />
            <div className="action-row">
              <button className="primary" disabled={saving || !title.trim()}>
                保存名称
              </button>
              <button
                type="button"
                className="secondary"
                disabled={saving}
                onClick={() => setEditing(null)}
              >
                取消
              </button>
            </div>
          </form>
        </Modal>
      )}
    </div>
  );
}

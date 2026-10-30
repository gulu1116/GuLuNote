import { useEffect, useState } from "react";
import { api, write } from "../data/server";
import { ErrorMessage } from "./Primitives";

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
    pdf_asset_ids?: string[];
  };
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
}: {
  current: string;
  busy: boolean;
  version: string;
  onSelect: (c: Conversation) => void;
}) {
  const [items, setItems] = useState<Conversation[]>([]),
    [query, setQuery] = useState("");
  const [editing, setEditing] = useState(""),
    [title, setTitle] = useState(""),
    [error, setError] = useState("");
  const load = () => api("/ai/sessions").then((r) => setItems(r.items));
  useEffect(() => {
    void load().catch((e) => setError(e.message));
  }, [version, current]);
  return (
    <details className="conversation-picker">
      <summary>
        最近对话
        {current
          ? ` · ${items.find((c) => c.id === current)?.title || "当前话题"}`
          : " · 新话题"}
      </summary>
      <input
        className="form-input"
        aria-label="查找对话"
        placeholder="按话题名称查找"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
      />
      <ErrorMessage message={error} />
      {!items.length && (
        <p className="inline-note">发出第一个问题后，对话会保存在这里。</p>
      )}
      <ul className="conversation-list">
        {items
          .filter((c) =>
            c.title.toLocaleLowerCase().includes(query.toLocaleLowerCase()),
          )
          .map((c) => (
            <li key={c.id}>
              <button
                className="text-button"
                disabled={busy}
                aria-current={current === c.id ? "true" : undefined}
                onClick={() => onSelect(c)}
              >
                {c.title}
              </button>
              <small>
                {c.count} 条 ·{" "}
                {new Date(c.updated_at).toLocaleDateString("zh-CN")}
              </small>
              {editing === c.id ? (
                <form
                  onSubmit={(e) => {
                    e.preventDefault();
                    void write(`/ai/sessions/${c.id}/title`, { title }, "PUT")
                      .then(() => {
                        setEditing("");
                        return load();
                      })
                      .catch((e) => setError(e.message));
                  }}
                >
                  <input
                    className="form-input"
                    autoFocus
                    aria-label="对话名称"
                    maxLength={128}
                    value={title}
                    onChange={(e) => setTitle(e.target.value)}
                  />
                  <button className="secondary" disabled={!title.trim()}>
                    保存名称
                  </button>
                  <button
                    type="button"
                    className="text-button"
                    onClick={() => setEditing("")}
                  >
                    取消
                  </button>
                </form>
              ) : (
                <button
                  className="text-button"
                  disabled={busy}
                  onClick={() => {
                    setEditing(c.id);
                    setTitle(c.title);
                  }}
                >
                  重命名对话
                </button>
              )}
            </li>
          ))}
      </ul>
      <p className="inline-note">
        显示最近记录中的 50
        个话题。返回历史对话时，会恢复当时的资料范围；服务配置变化后请开始新话题。
      </p>
    </details>
  );
}

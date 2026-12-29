import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, write } from "../data/session";
import { useLibrary } from "../data/context";
import { ErrorMessage } from "./Primitives";

type Change = {
  id: string;
  note_id: string;
  created_at: string;
  state: string;
  can_undo: boolean;
  payload_json: {
    title: string;
    added_tag_ids: string[];
    automatic?: boolean;
    before: { folder_id: string; path?: string[] };
    after: { folder_id: string; path?: string[] };
  };
};
export function OrganizationHistory({ noteId }: { noteId?: string }) {
  const { reload } = useLibrary();
  const [items, setItems] = useState<Change[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");
  const load = async () =>
    setItems(
      (
        await api<{ items: Change[] }>(
          "/ai/organization/operations" + (noteId ? `?note_id=${noteId}` : ""),
        )
      ).items,
    );
  useEffect(() => {
    const update = () => void load().catch((e) => setError(e.message));
    update();
    window.addEventListener("gulunote:organization", update);
    return () => window.removeEventListener("gulunote:organization", update);
  }, [noteId]);
  return (
    <section className="organization-history">
      <h3>整理记录</h3>
      <ErrorMessage message={error} />
      {!items.length && <p className="inline-note">还没有应用过整理建议。</p>}
      {items.map((item) => (
        <article className="file-row" key={item.id}>
          <div>
            <Link to={`/notes/${item.note_id}`}>{item.payload_json.title}</Link>
            {item.payload_json.before.path && (
              <p className="inline-note">
                {item.payload_json.before.path.join(" / ")} →{" "}
                {item.payload_json.after.path?.join(" / ")}
              </p>
            )}
            <p className="inline-note">
              {new Date(item.created_at).toLocaleString("zh-CN")} ·{" "}
              {item.payload_json.automatic ? "自动整理" : "手动确认"} ·{" "}
              {item.state === "reverted" ? "已撤销" : "已应用"} · 追加{" "}
              {item.payload_json.added_tag_ids.length} 个标签
            </p>
          </div>
          {item.can_undo && (
            <button
              className="secondary"
              disabled={!!busy}
              onClick={async () => {
                setBusy(item.id);
                setError("");
                try {
                  await write(`/ai/organization/operations/${item.id}/undo`);
                  await reload();
                  await load();
                  window.dispatchEvent(new Event("gulunote:organization"));
                } catch (e) {
                  setError((e as Error).message);
                } finally {
                  setBusy("");
                }
              }}
            >
              撤销本次整理
            </button>
          )}
        </article>
      ))}
    </section>
  );
}

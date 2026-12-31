import { watchRefresh } from "../lib/observe";
import { secondaryButton } from "./buttons";
import { useEffect, useLayoutEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { useSubmission } from "../hooks/submission";
import { recoveryScope, write } from "../data/session";
import { useItemPoll } from "../hooks/item-poll";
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
    before: { path?: string[] };
    after: { path?: string[] };
  };
};
export function OrganizationHistory({ noteId }: { noteId?: string }) {
  const { reload } = useLibrary();
  const [items, setItems] = useState<Change[]>([]);
  const { busy, error, setError, submit } = useSubmission();
  const { access, current, refresh } = useItemPoll<Change>(
    "/ai/organization/operations" + (noteId ? `?note_id=${noteId}` : ""),
    (items, message) => {
      if (items) setItems(items);
      else setError(message);
    },
  );
  useLayoutEffect(() => {
    setItems((old) => old.length ? [] : old);
    setError("");
  }, [current]);
  // Undo waits for this view's read before notifying other views.
  const notice = useMemo(() => new Event("gulunote:organization"), [current]);
  useEffect(() => {
    void refresh();
    const update = (event?: Event) => {
      if (event !== notice) void refresh();
    };
    return watchRefresh(update, ["gulunote:organization"]);
  }, [notice]);

  function undo(id: string) {
    if (!current()) return;
    return submit(async () => {
      try {
        await write(`/ai/organization/operations/${id}/undo`);
        if (access !== recoveryScope()) return;
        await reload();
        if ((await refresh()) !== false && access === recoveryScope())
          window.dispatchEvent(notice);
      } catch (e) {
        if (current()) throw e;
      }
    });
  }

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
          {item.can_undo &&
            secondaryButton(
              "撤销本次整理",
              () => undo(item.id),
              busy,
            )}
        </article>
      ))}
    </section>
  );
}

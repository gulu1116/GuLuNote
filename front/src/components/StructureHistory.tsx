import { ask } from "../lib/confirm";
import { useEffect, useState } from "react";
import { Modal, ErrorMessage } from "./Primitives";
import { structureHistory, undoStructure } from "../data/commands";
import { savePendingEditor } from "../data/pending-editor";
import type { Note } from "../data/types";
import { useLibrary } from "../data/context";

const labels: Record<string, string> = {
  title: "标题",
  tag_ids: "标签",
  folder_id: "目录",
  archived: "归档",
  is_favorite: "收藏",
  is_pinned: "置顶",
};
export function StructureHistory({
  note,
  onClose,
}: {
  note: Note;
  onClose: () => void;
}) {
  const [result, setResult] =
    useState<Awaited<ReturnType<typeof structureHistory>>>();
  const [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  const { replace } = useLibrary();
  useEffect(() => {
    let active = true;
    setResult(undefined);
    setError("");
    void structureHistory(note)
      .then((r) => {
        if (active) setResult(r);
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [note.id, note.origin?.edit_token]);
  async function undo(item: NonNullable<typeof result>["items"][number]) {
    if (
      !result ||
      !(await ask({
        title: "撤销字段修改",
        message: "仅撤销此字段并保留其它修改？",
        confirm: "撤销修改",
      }))
    )
      return;
    setBusy(true);
    try {
      await savePendingEditor(note.id);
      replace(await undoStructure(note, result.tree_revision, item));
      onClose();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <Modal title="结构变更" onClose={onClose}>
      <ErrorMessage message={error} />
      {!result && !error && <p>正在核对变更…</p>}
      {result && !result.items.length && (
        <p>最近 100 次修订内没有可核实的结构变更。</p>
      )}
      {result?.items.map((item) => (
        <section key={item.event_id + item.field}>
          <strong>{labels[item.field]}</strong>
          <p>
            {JSON.stringify(item.before)} → {JSON.stringify(item.after)}
          </p>
          <small>
            {new Date(item.time).toLocaleString()} · {item.source}
            {item.batch_id && " · 批次 " + item.batch_id}
          </small>
          <button
            disabled={busy || !item.available}
            onClick={() => void undo(item)}
          >
            {item.available ? "撤销此字段" : "后续已修改"}
          </button>
        </section>
      ))}
    </Modal>
  );
}

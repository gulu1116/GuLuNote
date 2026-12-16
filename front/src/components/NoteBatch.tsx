import { useState } from "react";
import { useLibrary } from "../data/context";
import { noteBatch, tagOptions } from "../data/server";
import { downloadBlob } from "../lib/export";
import { folderPath } from "../lib/domain";
import { Modal, ErrorMessage } from "./Primitives";

type Preview = {
  batch_id: string;
  ready: string[];
  conflicts: string[];
  total: number;
};
export function NoteBatch({
  selection,
  selectionId,
  onComplete,
  onClose,
}: {
  selection: Record<string, string>;
  selectionId?: string;
  onComplete: (ids: string[]) => void;
  onClose: () => void;
}) {
  const { data, reload } = useLibrary();
  const [action, setAction] = useState("add"),
    [target, setTarget] = useState(""),
    [value, setValue] = useState(true);
  const [preview, setPreview] = useState<Preview>(),
    [ids, setIds] = useState<string[]>([]);
  const [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  const [failures, setFailures] = useState<Record<string, string>>({});
  async function submit() {
    setBusy(true);
    setError("");
    try {
      if (!preview) {
        const result = await noteBatch("batch-preview", {
          selected: selection,
          selection_id: selectionId,
          action,
          target,
          value,
        });
        setPreview(result);
        setIds(result.ready);
        setFailures(
          Object.fromEntries(
            result.conflicts.map((id: string) => [id, "REVISION_CONFLICT"]),
          ),
        );
        return;
      }
      const result = await noteBatch("batch", {
        batch_id: preview.batch_id,
        note_ids: ids,
      });
      const failed = { ...failures };
      for (const id of ids)
        if (result.items[id] !== "success") failed[id] = result.items[id];
      onComplete(ids.filter((id) => result.items[id] === "success"));
      setFailures(failed);
      setIds([]);
      await reload();
      if (!Object.keys(failed).length) onClose();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <Modal title="批量管理" onClose={onClose}>
      <ErrorMessage message={error} />
      <fieldset disabled={busy || !!preview}>
        <select
          className="form-input"
          aria-label="批量操作"
          value={action}
          onChange={(e) => {
            setTarget("");
            setAction(e.target.value);
          }}
        >
          {Object.entries({
            add: "追加标签",
            remove: "移除指定标签",
            move: "移动",
            favorite: "收藏",
            archive: "归档",
            export: "导出服务版本",
            trash: "移入回收站",
          }).map(([key, name]) => (
            <option key={key} value={key}>
              {name}
            </option>
          ))}
        </select>
        {action === "add" && (
          <input
            className="form-input"
            maxLength={128}
            placeholder="标签名称"
            value={target}
            onChange={(e) => setTarget(e.target.value)}
          />
        )}
        {(action === "remove" || action === "move") && (
          <select
            className="form-input"
            value={target}
            onChange={(e) => setTarget(e.target.value)}
          >
            <option value="">请选择</option>
            {(action === "move"
              ? data!.folders.map((f) => ({
                  id: f.id,
                  name: folderPath(data!.folders, f.id, f.section),
                }))
              : tagOptions()
            ).map((t) => (
              <option key={t.id} value={t.id}>
                {t.name}
              </option>
            ))}
          </select>
        )}
        {(action === "favorite" || action === "archive") && (
          <label>
            <input
              type="checkbox"
              checked={value}
              onChange={(e) => setValue(e.target.checked)}
            />
            设定，取消勾选将解除
          </label>
        )}
      </fieldset>
      {preview && (
        <>
          <p>
            共 {preview.total} 篇，可确认 {preview.ready.length} 篇，冲突{" "}
            {preview.conflicts.length} 篇
          </p>
          <div className="version-preview">
            {Object.keys(selection).map((id) => (
              <div key={id}>
                <label>
                  <input
                    type="checkbox"
                    disabled={!!failures[id] || busy}
                    checked={ids.includes(id)}
                    onChange={(e) =>
                      setIds(
                        e.target.checked
                          ? [...ids, id]
                          : ids.filter((x) => x !== id),
                      )
                    }
                  />
                  {data!.notes.find((n) => n.id === id)?.title || id} · r
                  {selection[id]} {failures[id]}
                </label>
              </div>
            ))}
          </div>
          {!!Object.keys(failures).length && (
            <button
              onClick={() =>
                downloadBlob(
                  new Blob([JSON.stringify(failures)]),
                  "conflicts.json",
                )
              }
            >
              下载失败原因
            </button>
          )}
        </>
      )}
      <button
        className="primary"
        disabled={busy || (!!preview && !ids.length)}
        onClick={() => void submit()}
      >
        {preview ? "确认选中 " + ids.length + " 篇" : "预览影响"}
      </button>
    </Modal>
  );
}

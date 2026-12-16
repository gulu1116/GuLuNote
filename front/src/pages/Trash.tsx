import { Link } from "react-router-dom";
import { useEffect, useState } from "react";
import { sectionNames } from "../data/types";
import { folderPath } from "../lib/domain";
import { api, write, rootOptions } from "../data/server";
import { useLibrary } from "../data/context";
import { ErrorMessage, Modal, PageHead } from "../components/Primitives";

type Item = {
  id: string;
  kind: "note" | "folder";
  title: string;
  revision: string;
  trashed_at: string;
  library_epoch: string;
  library_id: string;
};
type Preview = {
  item: Item;
  preview_token: string;
  notes: number;
  folders: number;
};

export function Trash() {
  const { reload, notify, data } = useLibrary();
  const [retention, setRetention] = useState({ value: 0, revision: "0" });
  const [recover, setRecover] = useState<Item | null>(null);
  const [destination, setDestination] = useState(""),
    [name, setName] = useState("");
  const [query, setQuery] = useState("");
  const [items, setItems] = useState<Item[]>([]);
  const [error, setError] = useState("");
  const [loaded, setLoaded] = useState(false);
  const [busy, setBusy] = useState(false);
  const [preview, setPreview] = useState<Preview | null>(null);
  const load = async () => {
    const [trash, settings] = await Promise.all([
      api<{ items: Item[] }>("/trash"),
      api("/settings"),
    ]);
    setItems(trash.items);
    const setting = settings.trash_retention_days || {
      value: 0,
      revision: "0",
    };
    setRetention(setting);
    setLoaded(true);
  };
  useEffect(() => {
    void load().catch((e) => setError(e.message));
  }, []);
  const act = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setError("");
    try {
      await fn();
      await reload();
      await load();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <section className="content-panel">
      <PageHead
        title="回收站"
        kicker=""
        description="笔记、附件和历史暂时保留。恢复后回到原目录；永久删除无法撤销。"
      />
      <ErrorMessage
        message={error}
        retry={() => void load().catch((e) => setError(e.message))}
      />
      {loaded && <Link to="/settings/editor">查看和修改回收站保留期限</Link>}
      {retention.value > 0 && (
        <p className="inline-note">
          已启用自动清理：超过 {retention.value}{" "}
          天的回收资料会永久删除。含有较新回收内容的文件夹会继续保留。
        </p>
      )}
      {!loaded && <p role="status">正在读取回收站…</p>}
      {loaded && !items.length && <p>回收站为空。</p>}
      <input
        className="form-input"
        placeholder="搜索回收站"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
      />
      {items
        .filter((item) =>
          item.title.toLowerCase().includes(query.toLowerCase()),
        )
        .map((item) => (
          <article className="file-row" key={item.id}>
            <div>
              <h3>{item.title}</h3>
              <p>
                {item.kind === "folder" ? "文件夹及其中资料" : "笔记"} ·{" "}
                {new Date(item.trashed_at).toLocaleString("zh-CN")}
              </p>
            </div>
            <div className="action-row">
              <button
                className="secondary"
                disabled={busy}
                onClick={() => {
                  setDestination("");
                  setName("");
                  setRecover(item);
                }}
              >
                恢复
              </button>
              <button
                className="text-button danger"
                disabled={busy}
                onClick={() =>
                  void act(async () => {
                    const data = await write("/trash/previews", {
                      library_id: item.library_id,
                      library_epoch: item.library_epoch,
                      target_type: item.kind,
                      target_id: item.id,
                    });
                    setPreview({ ...data, item });
                  })
                }
              >
                永久删除…
              </button>
            </div>
          </article>
        ))}
      {recover && (
        <Modal title={"恢复 " + recover.title} onClose={() => setRecover(null)}>
          <p>如原目录也在回收站，可先恢复父目录，或在下方另选位置。</p>
          <ErrorMessage message={error} />
          <select
            className="form-input"
            aria-label="恢复位置"
            value={destination}
            onChange={(e) => setDestination(e.target.value)}
          >
            <option value="">原位置</option>
            {rootOptions().map((r) => (
              <option key={r.id} value={r.id}>
                {sectionNames[r.code]}
              </option>
            ))}
            {data!.folders.map((f) => (
              <option key={f.id} value={f.id}>
                {folderPath(data!.folders, f.id, f.section)}
              </option>
            ))}
          </select>
          {recover.kind === "folder" && (
            <input
              className="form-input"
              placeholder="遇到同名目录时输入新名称"
              maxLength={255}
              value={name}
              onChange={(e) => setName(e.target.value)}
            />
          )}
          <button
            disabled={busy}
            className="primary"
            onClick={() =>
              void act(async () => {
                await write(
                  "/trash/" + recover.kind + "/" + recover.id + "/restore",
                  {
                    library_id: recover.library_id,
                    library_epoch: recover.library_epoch,
                    expected_revision: recover.revision,
                    target_folder_id: destination || undefined,
                    new_name: name.trim() || undefined,
                  },
                );
                setRecover(null);
              })
            }
          >
            确认恢复
          </button>
        </Modal>
      )}
      {preview && (
        <Modal title="永久删除资料" onClose={() => setPreview(null)}>
          <p>
            将永久删除“{preview.item.title}”，包含 {preview.folders} 个文件夹、
            {preview.notes} 篇笔记及其附件和历史。此操作无法恢复。
          </p>
          <button
            className="danger-button"
            disabled={busy}
            onClick={() =>
              void act(async () => {
                await write("/deletions", {
                  preview_token: preview.preview_token,
                });
                setPreview(null);
              })
            }
          >
            确认永久删除
          </button>
        </Modal>
      )}
    </section>
  );
}

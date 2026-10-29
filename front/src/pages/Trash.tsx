import { useEffect, useState } from "react";
import { api, write } from "../data/server";
import { useLibrary } from "../data/context";
import { ErrorMessage, Modal, PageHead } from "../components/Primitives";

type Item = {
  id: string;
  kind: "note" | "folder";
  title: string;
  revision: string;
  trashed_at: string;
};
type Preview = {
  item: Item;
  preview_token: string;
  notes: number;
  folders: number;
};

export function Trash() {
  const { reload, notify } = useLibrary();
  const [items, setItems] = useState<Item[]>([]);
  const [error, setError] = useState("");
  const [loaded, setLoaded] = useState(false);
  const [busy, setBusy] = useState(false);
  const [preview, setPreview] = useState<Preview | null>(null);
  const load = async () => {
    setItems((await api<{ items: Item[] }>("/trash")).items);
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
      {!loaded && <p role="status">正在读取回收站…</p>}
      {loaded && !items.length && <p>回收站为空。</p>}
      {items.map((item) => (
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
              onClick={() =>
                void act(() =>
                  write(`/trash/${item.kind}/${item.id}/restore`, {
                    expected_revision: item.revision,
                  }),
                )
              }
            >
              恢复
            </button>
            <button
              className="text-button danger"
              disabled={busy}
              onClick={() =>
                void act(async () => {
                  const data = await write("/trash/previews", {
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

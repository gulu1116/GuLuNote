import { Link } from "react-router-dom";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { sectionNames } from "../data/types";
import { folderPath } from "../lib/domain";
import {
  api,
  write,
  rootOptions,
  recoveryGroup,
  libraryScope,
  recoveryScope,
  type RecoveryGroup,
} from "../data/server";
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
  const { reload } = useLibrary();
  const [retention, setRetention] = useState({ value: 0, revision: "0" });
  const [recover, setRecover] = useState<Item | null>(null);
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
        <RestoreDialog
          recover={recover}
          busy={busy}
          error={error}
          onClose={() => setRecover(null)}
          onConfirm={(restore) =>
            void act(async () => {
              await restore();
              setRecover(null);
            })
          }
        />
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

function RestoreDialog({
  recover,
  busy,
  error,
  onClose,
  onConfirm,
}: {
  recover: Item;
  busy: boolean;
  error: string;
  onClose: () => void;
  onConfirm: (restore: () => Promise<void>) => void;
}) {
  const { data } = useLibrary();
  const [destination, setDestination] = useState(""),
    [name, setName] = useState("");
  const restore = async () => {
    const result = await write(
      "/trash/" + recover.kind + "/" + recover.id + "/restore",
      {
        library_id: recover.library_id,
        library_epoch: recover.library_epoch,
        expected_revision: recover.revision,
        target_folder_id: destination || undefined,
        new_name: name.trim() || undefined,
      },
    );
    if (!result?.restored || result.id !== recover.id)
      throw Error("请重新核对恢复结果");
  };
  return (
    <Modal title={"恢复 " + recover.title} onClose={onClose}>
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
        onClick={() => onConfirm(restore)}
      >
        确认恢复
      </button>
    </Modal>
  );
}

// 在原链接上复用回收站的确认框，取消与恢复均不向历史栈插入中间页。
export function RecoverNote({
  noteId,
  scope,
  group,
  recheck,
}: {
  noteId: string;
  scope: string;
  group: RecoveryGroup;
  recheck: () => void;
}) {
  const { reload } = useLibrary();
  const [item, setItem] = useState<Item | null>(null);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const live = useRef(false);
  useLayoutEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
    };
  }, []);
  const current = () => live.current && scope === recoveryScope();
  async function review(restore?: () => Promise<void>) {
    setBusy(true);
    try {
      const checked = await recoveryGroup(noteId, scope);
      if (!current() || checked?.kind !== group.kind || checked.id !== group.id)
        throw Error();
      if (!restore) {
        // 仅为已获准的组取当前修订与确认信息，不从全表推断笔记归属。
        const result = await api<{ items: Item[] }>(
          "/trash",
          { cache: "no-store" },
          false,
        );
        const row = result.items.find(
          (r) =>
            r.kind === group.kind &&
            r.id === group.id &&
            r.library_id + "." + r.library_epoch === libraryScope() &&
            /^[1-9]\d*$/.test(r.revision),
        );
        if (!current() || !row) throw Error();
        setItem(row);
      } else {
        await restore();
        if (!current()) return;
        setItem(null);
        await reload();
        if (current()) recheck();
      }
    } catch {
      if (live.current) {
        setItem(null);
        setFailed(true);
      }
    } finally {
      if (live.current) setBusy(false);
    }
  }
  if (failed || scope !== recoveryScope())
    return <p role="alert">暂时无法读取原笔记。</p>;
  return (
    <>
      <p>
        {group.kind === "folder"
          ? "这篇笔记随文件夹移入了回收站，恢复将包含同组资料。"
          : "这篇笔记在回收站中。"}
      </p>
      <button className="primary" disabled={busy} onClick={() => void review()}>
        {group.kind === "folder" ? "恢复所在文件夹…" : "恢复原笔记…"}
      </button>
      {item && (
        <RestoreDialog
          recover={item}
          busy={busy}
          error=""
          onClose={() => {
            if (!busy) setItem(null);
          }}
          onConfirm={(restore) => void review(restore)}
        />
      )}
    </>
  );
}

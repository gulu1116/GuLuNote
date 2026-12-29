import { ask } from "../lib/confirm";
import { useEffect, useState } from "react";
import { api, write, capabilities } from "../data/session";
import { useLibrary } from "../data/context";
import { folderPath } from "../lib/domain";
import { ErrorMessage } from "./Primitives";
type Preference = {
  id: string;
  keyword: string;
  folder_id: string;
  enabled: boolean;
  revision: string;
  updated_at?: string;
};
export function ClassificationPreferences() {
  const { data } = useLibrary();
  const [items, setItems] = useState<Preference[]>([]),
    [keyword, setKeyword] = useState(""),
    [folder, setFolder] = useState(""),
    [editing, setEditing] = useState<Preference>(),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  const local = capabilities()?.management;
  const load = () =>
    api("/ai/classification/preferences").then((r) => setItems(r.items));
  useEffect(() => {
    if (local) void load().catch((e) => setError(e.message));
  }, [local]);
  const act = async (path: string, payload = {}, method = "POST") => {
    setBusy(true);
    try {
      await write(path, payload, method);
      await load();
      setError("");
      return true;
    } catch (e) {
      setError((e as Error).message);
      return false;
    } finally {
      setBusy(false);
    }
  };
  if (!local) return null;
  return (
    <details className="classification-preferences">
      <summary>分类偏好</summary>
      <p>只在建议位置时参考，不会自动移动笔记。</p>
      <ErrorMessage message={error} />
      {items.map((p) => {
        const target = data!.folders.find((f) => f.id === p.folder_id);
        return (
          <div className="file-row" key={p.id}>
            <span>
              包含“{p.keyword}”时优先建议：
              {target
                ? folderPath(data!.folders, target.id, target.section)
                : "目标已删除"}{" "}
              · {p.enabled ? "已启用" : "已暂停"}
              {p.updated_at && (
                <small>
                  {" "}
                  · {new Date(p.updated_at).toLocaleString("zh-CN")}
                </small>
              )}
            </span>
            <button
              className="text-button"
              disabled={busy}
              onClick={() => {
                setEditing(p);
                setKeyword(p.keyword);
                setFolder(p.folder_id);
              }}
            >
              修改偏好
            </button>
            <button
              className="secondary"
              disabled={busy}
              onClick={() =>
                void act(
                  `/ai/classification/preferences/${p.id}/state`,
                  { enabled: !p.enabled, expected_revision: p.revision },
                  "PUT",
                )
              }
            >
              {p.enabled ? "暂停" : "启用"}
            </button>
            <button
              className="text-button"
              disabled={busy}
              onClick={async () => {
                if (
                  await ask({
                    title: "删除分类偏好",
                    message: "删除关键词「" + p.keyword + "」的分类偏好？",
                    confirm: "删除偏好",
                    danger: true,
                  })
                )
                  void act(
                    `/ai/classification/preferences/${p.id}/delete`,
                  ).then((ok) => {
                    if (ok && editing?.id === p.id) {
                      setEditing(undefined);
                      setKeyword("");
                      setFolder("");
                    }
                  });
              }}
            >
              删除偏好
            </button>
          </div>
        );
      })}
      <label>
        内容关键词
        <input
          className="form-input"
          value={keyword}
          maxLength={128}
          onChange={(e) => setKeyword(e.target.value)}
        />
      </label>
      <label>
        优先建议的目录
        <select
          className="form-input"
          aria-label="优先建议的目录"
          value={folder}
          onChange={(e) => setFolder(e.target.value)}
        >
          <option value="">选择具体文件夹</option>
          {data!.folders
            .filter((f) => f.section !== "inbox")
            .map((f) => (
              <option value={f.id} key={f.id}>
                {folderPath(data!.folders, f.id, f.section)}
              </option>
            ))}
        </select>
      </label>
      {!data!.folders.some((f) => f.section !== "inbox") && (
        <p className="inline-note">
          请先在工作、学习或生活分区新建一个文件夹。
        </p>
      )}
      <button
        className="secondary"
        disabled={busy || !keyword.trim() || !folder}
        onClick={() =>
          void act(
            "/ai/classification/preferences" +
              (editing ? "/" + editing.id : ""),
            {
              keyword,
              folder_id: folder,
              ...(editing ? { expected_revision: editing.revision } : {}),
            },
            editing ? "PUT" : "POST",
          ).then((ok) => {
            if (ok) {
              setEditing(undefined);
              setKeyword("");
              setFolder("");
            }
          })
        }
      >
        {editing ? "保存偏好修改" : "保存分类偏好"}
      </button>
      {editing && (
        <button
          className="text-button"
          onClick={() => {
            setEditing(undefined);
            setKeyword("");
            setFolder("");
          }}
        >
          取消修改
        </button>
      )}
    </details>
  );
}

export function RememberClassification({
  noteId,
  keyword: initial,
}: {
  noteId: string;
  keyword: string;
}) {
  const { data } = useLibrary();
  const note = data!.notes.find((n) => n.id === noteId);
  const [keyword, setKeyword] = useState(initial),
    [busy, setBusy] = useState(false),
    [message, setMessage] = useState("");
  if (
    !capabilities()?.management ||
    !note?.folderId ||
    note.section === "inbox"
  )
    return null;
  return (
    <details>
      <summary>以后这类笔记优先建议这里</summary>
      <p>只记录这个关键词和当前目录，不自动移动笔记。</p>
      <label>
        内容关键词
        <input
          className="form-input"
          value={keyword}
          maxLength={128}
          onChange={(e) => setKeyword(e.target.value)}
        />
      </label>
      <button
        className="secondary"
        disabled={busy || !keyword.trim()}
        onClick={() => {
          setBusy(true);
          void write("/ai/classification/preferences", {
            keyword,
            folder_id: note.folderId,
          })
            .then(() => setMessage("偏好已保存，可在设置中修改或关闭"))
            .catch((e) => setMessage(e.message))
            .finally(() => setBusy(false));
        }}
      >
        确认记住这个偏好
      </button>
      <p role="status">{message}</p>
    </details>
  );
}

import { useEffect, useState } from "react";
import { api, write } from "../data/server";
import { useLibrary } from "../data/context";
import { folderPath } from "../lib/domain";
import { ErrorMessage } from "./Primitives";
type Preference = {
  id: string;
  keyword: string;
  folder_id: string;
  enabled: boolean;
};
export function ClassificationPreferences() {
  const { data } = useLibrary();
  const [items, setItems] = useState<Preference[]>([]),
    [keyword, setKeyword] = useState(""),
    [folder, setFolder] = useState(""),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  const load = () =>
    api("/ai/classification/preferences").then((r) => setItems(r.items));
  useEffect(() => {
    void load().catch((e) => setError(e.message));
  }, []);
  const act = async (path: string, payload = {}, method = "POST") => {
    setBusy(true);
    try {
      await write(path, payload, method);
      await load();
      setError("");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <details className="classification-preferences">
      <summary>分类偏好</summary>
      <p>
        只在建议位置时参考，不会自动移动笔记。可修改目标或关键词后重新添加。
      </p>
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
            </span>
            <button
              className="secondary"
              disabled={busy}
              onClick={() =>
                void act(
                  `/ai/classification/preferences/${p.id}/state`,
                  { enabled: !p.enabled },
                  "PUT",
                )
              }
            >
              {p.enabled ? "暂停" : "启用"}
            </button>
            <button
              className="text-button"
              disabled={busy}
              onClick={() =>
                void act(`/ai/classification/preferences/${p.id}/delete`)
              }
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
      <button
        className="secondary"
        disabled={busy || !keyword.trim() || !folder}
        onClick={() =>
          void act("/ai/classification/preferences", {
            keyword,
            folder_id: folder,
          })
        }
      >
        保存分类偏好
      </button>
    </details>
  );
}

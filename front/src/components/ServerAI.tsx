import { useEffect, useState } from "react";
import { api, write, selectedProvider, waitAI } from "../data/server";
import { Modal, ErrorMessage } from "./Primitives";
import { type Note } from "../data/types";
import { useLibrary } from "../data/context";
import { folderPath } from "../lib/domain";
export function ProviderChoice() {
  const [items, setItems] = useState<any[]>([]);
  const [value, setValue] = useState(
    localStorage.getItem("gulunote.provider") || "",
  );
  const [error, setError] = useState("");
  const load = () =>
    api("/providers")
      .then((r) => {
        setItems(r.items);
        setError("");
        if (value && !r.items.some((p: any) => p.id === value)) {
          setValue("");
          localStorage.removeItem("gulunote.provider");
        }
      })
      .catch((e) => setError(e.message));
  useEffect(() => {
    void load();
  }, []);
  return (
    <>
      <ErrorMessage message={error} retry={() => void load()} />
      <select
        aria-label="服务商与模型"
        value={value}
        onChange={(e) => {
          setValue(e.target.value);
          localStorage.setItem("gulunote.provider", e.target.value);
        }}
      >
        <option value="">选择服务商与模型</option>
        {items
          .filter((p) => p.kind === "mock" || Boolean(p.model))
          .map((p) => (
            <option key={p.id} value={p.id}>
              {p.display_name} · {p.kind === "mock" ? "模拟服务" : p.model}
              {p.parameters_json?.agent_mode ? " · Agent" : ""}
            </option>
          ))}
      </select>
    </>
  );
}
export function ServerAnalysis({
  note,
  onClose,
}: {
  note: Note;
  onClose: () => void;
}) {
  const [result, setResult] = useState<any>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const { data, reload } = useLibrary();
  const [folder, setFolder] = useState("");
  const [selectedTags, setSelectedTags] = useState<string[]>([]);
  return (
    <Modal title="分析当前笔记" onClose={onClose}>
      <p>将发送已保存的标题和正文。摘要独立存储，不改写正文。</p>
      <ProviderChoice />
      <ErrorMessage message={error} />
      <button
        className="primary"
        disabled={busy}
        onClick={async () => {
          setBusy(true);
          setError("");
          setResult(undefined);
          setFolder("");
          setSelectedTags([]);
          try {
            const r = await write("/ai/analyses", {
              note_id: note.id,
              source_revision: String(note.revision),
              provider_id: await selectedProvider(),
            });
            setResult(await waitAI(r.request_id));
          } catch (e) {
            setError((e as Error).message);
          } finally {
            setBusy(false);
          }
        }}
      >
        确认分析
      </button>
      {result && (
        <>
          <p>{result.result_json.mock ? "模拟结果" : "分析结果"}</p>
          {result.result_json.agent && (
            <p>
              知识库 Agent 已完成 {result.result_json.agent_steps.length}{" "}
              次资料查阅。
            </p>
          )}
          <p>{result.result_json.summary}</p>
          <p>关键词：{result.result_json.keywords.join("、")}</p>
          <fieldset>
            <legend>标签建议（仅应用勾选项）</legend>
            {result.result_json.tag_suggestions.map((tag: string) => (
              <label className="checkline" key={tag}>
                <input
                  type="checkbox"
                  checked={selectedTags.includes(tag)}
                  onChange={(e) =>
                    setSelectedTags(
                      e.target.checked
                        ? [...selectedTags, tag]
                        : selectedTags.filter((value) => value !== tag),
                    )
                  }
                />
                {tag}
              </label>
            ))}
          </fieldset>
          <label>
            目录建议（确认后才移动）
            <select
              className="form-input"
              value={folder}
              onChange={(e) => setFolder(e.target.value)}
            >
              <option value="">保持当前目录</option>
              {result.result_json.folder_candidates.map((f: any) => (
                <option key={f.folder_id} value={f.folder_id}>
                  {folderPath(data!.folders, f.folder_id, note.section)} ·{" "}
                  {f.reason}
                </option>
              ))}
              {(result.result_json.new_folder_proposals || []).map(
                (p: any, i: number) => (
                  <option key={i} value={`new:${i}`}>
                    新建 {p.segments.join(" / ")} · {p.reason}
                  </option>
                ),
              )}
            </select>
          </label>
          <button
            disabled={busy}
            onClick={async () => {
              setBusy(true);
              setError("");
              try {
                await write(`/ai/analyses/${result.id}/apply`, {
                  source_revision: result.analysis.source_revision,
                  tree_revision: result.analysis.tree_revision,
                  content_hash: result.analysis.content_hash,
                  tag_names: selectedTags,
                  ...(folder.startsWith("new:")
                    ? {
                        new_folder_proposal:
                          result.result_json.new_folder_proposals[
                            Number(folder.slice(4))
                          ],
                      }
                    : folder
                      ? { folder_id: folder }
                      : {}),
                });
                await reload();
                onClose();
              } catch (e) {
                setError((e as Error).message);
              } finally {
                setBusy(false);
              }
            }}
          >
            确认应用所选目录与标签
          </button>
        </>
      )}
    </Modal>
  );
}

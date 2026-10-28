import { useEffect, useState } from "react";
import { api, write, selectedProvider, waitAI } from "../data/server";
import { Modal, ErrorMessage } from "./Primitives";
import { type Note } from "../data/types";
import { useLibrary } from "../data/context";
import { type Provider, providerReady, providerStatus } from "../lib/providers";
import { useNavigate } from "react-router-dom";
import { useRef } from "react";
import { folderPath } from "../lib/domain";
export function ProviderChoice({
  onSelect,
}: {
  onSelect?: (p: Provider | undefined) => void;
}) {
  const [items, setItems] = useState<Provider[]>([]),
    [value, setValue] = useState(
      () => localStorage.getItem("gulunote.provider") || "",
    ),
    [error, setError] = useState("");
  const latest = useRef(onSelect);
  latest.current = onSelect;
  const navigate = useNavigate();
  const load = async () => {
    try {
      const r = await api<{ items: Provider[] }>("/providers");
      setItems(r.items);
      setError("");
      const saved = localStorage.getItem("gulunote.provider");
      const chosen =
        r.items.find((p) => p.id === saved) || r.items.find(providerReady);
      if (chosen) {
        setValue(chosen.id);
        localStorage.setItem("gulunote.provider", chosen.id);
      } else {
        setValue("");
        localStorage.removeItem("gulunote.provider");
      }
      latest.current?.(chosen);
    } catch (e) {
      setError((e as Error).message);
      latest.current?.(undefined);
    }
  };
  useEffect(() => {
    void load();
    window.addEventListener("gulunote:providers", load);
    return () => window.removeEventListener("gulunote:providers", load);
  }, []);
  return (
    <div className="provider-choice">
      <ErrorMessage message={error} retry={() => void load()} />
      <select
        className="secondary"
        aria-label="服务商与模型"
        value={value}
        onChange={(e) => {
          setValue(e.target.value);
          localStorage.setItem("gulunote.provider", e.target.value);
          latest.current?.(items.find((p) => p.id === e.target.value));
        }}
      >
        <option value="">选择 AI 服务</option>
        {items.map((p) => (
          <option value={p.id} key={p.id}>
            {p.display_name} · {p.model || "未选模型"} · {providerStatus(p)}
          </option>
        ))}
      </select>
      <button className="text-button" onClick={() => navigate("/settings/ai")}>
        {items.length ? "管理 AI 服务" : "连接 AI"}
      </button>
    </div>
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
  const [ready, setReady] = useState(false);
  const controller = useRef<AbortController | null>(null);
  useEffect(() => {
    let active = true;
    api(`/notes/${note.id}/analysis`)
      .then((r) => {
        if (active && r) setResult(r);
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [note.id]);
  const { data, reload } = useLibrary();
  const [folder, setFolder] = useState("");
  const [selectedTags, setSelectedTags] = useState<string[]>([]);
  return (
    <Modal side title="分析当前笔记" onClose={onClose}>
      <p>将发送已保存的标题和正文。摘要独立存储，不改写正文。</p>
      <ProviderChoice onSelect={(p) => setReady(providerReady(p))} />
      <ErrorMessage message={error} />
      <button
        className="primary"
        disabled={busy || !ready}
        onClick={async () => {
          setBusy(true);
          setError("");
          const abort = new AbortController();
          controller.current = abort;
          setFolder("");
          setSelectedTags([]);
          try {
            const r = await write("/ai/analyses", {
              note_id: note.id,
              source_revision: String(note.revision),
              provider_id: await selectedProvider(),
            });
            setResult(await waitAI(r.request_id, abort.signal));
          } catch (e) {
            setError((e as Error).message);
          } finally {
            setBusy(false);
          }
        }}
      >
        {result ? "重新分析" : "确认分析"}
      </button>
      {busy && (
        <p role="status">
          正在分析；关闭面板后可稍后重新查看。
          <button
            className="secondary"
            onClick={() => controller.current?.abort()}
          >
            停止分析
          </button>
        </p>
      )}
      {result && (
        <>
          {String(result.analysis.source_revision) !==
            String(note.revision) && (
            <p role="alert">
              正文已更新。这是之前的分析，重新分析后才能应用建议。
            </p>
          )}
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
            disabled={
              busy ||
              String(result.analysis.source_revision) !== String(note.revision)
            }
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

import { ask } from "../lib/confirm";
import { backlinkURL, type BacklinkHit } from "../lib/backlink";
import { savePendingEditor } from "../data/pending-editor";
import { downloadBlob, safeName } from "../lib/export";
import { api, write } from "../data/session";
import { canReviewOriginals, reviewDeviceAssets } from "../data/server";
import { Inspector } from "./Inspector";
import { ServerAnalysis } from "./ServerAI";
import { useState, useEffect } from "react";
import { useNavigate } from "react-router-dom";
import { useLibrary } from "../data/context";
import { type Note, type Asset } from "../data/types";
import { Modal, ErrorMessage, Empty } from "./Primitives";
import { MarkdownView, useAssetUrl } from "./MarkdownView";
import { demoMode, request } from "../data/repository";
import { canPreviewText, decodeText } from "../lib/text-preview";
import { referencedNotes } from "../lib/note-links";
function AssetRow({
  asset,
  onDelete,
  onInsert,
}: {
  asset: Asset;
  onDelete: () => void;
  onInsert: () => void;
}) {
  const url = useAssetUrl(asset);
  const [confirm, setConfirm] = useState(false);
  const [preview, setPreview] = useState<string | null>(null);
  const [previewError, setPreviewError] = useState("");
  const [loading, setLoading] = useState(false);
  const read = async () => {
    setLoading(true);
    setPreviewError("");
    try {
      if (asset.size > 2 * 1024 * 1024)
        throw Error("文件较大，请下载原文件查看（在线文本预览上限 2 MiB）。");
      const response = await fetch(url!);
      if (!response.ok) throw Error("文件读取失败，请重试或下载原文件。");
      setPreview(decodeText(new Uint8Array(await response.arrayBuffer())));
    } catch (e) {
      setPreviewError((e as Error).message);
    } finally {
      setLoading(false);
    }
  };
  return (
    <div className="file-row" id={"asset-" + asset.id}>
      <strong>{asset.name}</strong>
      <small>
        {asset.type.startsWith("image/") ? "图片" : "附件"} ·{" "}
        {(asset.size / 1024).toFixed(1)} KiB ·{" "}
        {demoMode ? "保存在此浏览器" : "已就绪"}
      </small>
      <div className="action-row">
        {url && canPreviewText(asset.name) && (
          <button
            className="text-button"
            disabled={loading}
            onClick={() => void read()}
          >
            {loading ? "正在读取…" : "只读查看"}
          </button>
        )}
        {url && (
          <a className="text-button" href={url} download={asset.name}>
            下载原文件
          </a>
        )}
        <button className="text-button" onClick={onInsert}>
          插入正文
        </button>
        <button
          className="text-button danger"
          onClick={() => setConfirm(!confirm)}
        >
          {demoMode ? "删除" : "解除关系"}
        </button>
      </div>
      <ErrorMessage message={previewError} />
      {preview !== null && (
        <div>
          <button className="text-button" onClick={() => setPreview(null)}>
            收起文本
          </button>
          <pre
            aria-label={`${asset.name} 只读内容`}
            style={{
              maxHeight: "50vh",
              overflow: "auto",
              whiteSpace: "pre-wrap",
              overflowWrap: "anywhere",
            }}
          >
            <code>{preview}</code>
          </pre>
        </div>
      )}
      {confirm && (
        <div className="error-message">
          {demoMode
            ? "删除后此资源链接将无法打开。"
            : "只解除本笔记的附件关系，原件另行审核清理。"}
          <button className="danger-button" onClick={onDelete}>
            {demoMode ? "确认删除" : "确认解除"}
          </button>{" "}
          <button className="secondary" onClick={() => setConfirm(false)}>
            取消
          </button>
        </div>
      )}
    </div>
  );
}
export function Attachments({
  note,
  onClose,
  onInsert,
  onFiles,
}: {
  note: Note;
  onClose: () => void;
  onInsert: (s: string) => void;
  onFiles: (files: File[]) => Promise<void>;
}) {
  const { data, run } = useLibrary();
  const [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  const [files, setFiles] = useState<
    { id: string; original_name: string }[] | null
  >(null);
  const assets = data!.assets.filter((a) => a.noteId === note.id);
  useEffect(() => {
    const id = new URLSearchParams(location.search).get("asset");
    if (!id) return;
    const row = document.getElementById("asset-" + id);
    if (row) row.scrollIntoView({ block: "center" });
    else setError("附件位置已变化，请重新核对");
  }, []);
  const [scan, setScan] = useState<string[]>([]);
  async function releaseDevice() {
    setBusy(true);
    setError("");
    setScan([]);
    setFiles(null);
    try {
      await savePendingEditor(note.id);
      const rows = await reviewDeviceAssets(note, (message) =>
        ask({
          title: "解除离线占用",
          message,
          confirm: "解除占用",
          danger: true,
        }),
      );
      setScan(
        rows.length ? rows : ["本次未解除任何占用，其他设备和未知依赖仍保留。"],
      );
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function review(id?: string) {
    setBusy(true);
    setError("");
    try {
      if (!note.origin) throw Error("请重新打开原笔记");
      const { library_id, library_epoch, authorization_version } = note.origin;
      if (id) {
        const body = {
          library_id,
          library_epoch,
          authorization_version,
          asset_id: id,
        };
        const r = await write("/deletion-previews/originals", body);
        if (r.protected.length)
          throw Error("仍有占用：" + r.protected.join("、"));
        if (
          !(await ask({
            title: "永久清理原件",
            message:
              "永久清理原件 " +
              r.file_name +
              " · " +
              r.bytes +
              " 字节\nSHA-256 " +
              r.sha256 +
              "\n请确认所有设备的离线草稿均已同步。清理后无法恢复。",
            confirm: "永久清理",
            danger: true,
          }))
        )
          return;
        await write("/deletions/originals", {
          ...body,
          preview_token: r.preview_token,
        });
      }
      setFiles((await api("/deletion-previews/originals/" + note.id)).items);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <Modal side title="附件" onClose={onClose}>
      <ErrorMessage message={error} />
      <label className="secondary file-button">
        {busy ? "正在保存文件…" : "选择图片或附件"}
        <input
          type="file"
          multiple
          disabled={busy}
          onChange={(e) => {
            const selected = Array.from(e.target.files || []);
            onClose();
            void onFiles(selected);
            e.target.value = "";
          }}
        />
      </label>
      {!demoMode && canReviewOriginals() && (
        <div>
          <button
            className="secondary"
            disabled={busy}
            onClick={() => void releaseDevice()}
          >
            核对本设备离线占用
          </button>
          {scan.map((line) => (
            <p key={line}>{line}</p>
          ))}
          <button
            className="secondary"
            disabled={busy}
            onClick={() => void review()}
          >
            核对无引用原件
          </button>
          {files?.length === 0 && <p>暂无可清理原件</p>}
          {files?.map((f) => (
            <button
              key={f.id}
              disabled={busy}
              onClick={() => void review(f.id)}
            >
              预览清理 · {f.original_name} · {f.id.slice(-6)}
            </button>
          ))}
        </div>
      )}
      {assets.map((a) => (
        <AssetRow
          key={a.id}
          asset={a}
          onDelete={async () => {
            if (
              data!.versions.some(
                (v) => v.noteId === note.id && v.body.includes(`asset:${a.id}`),
              ) ||
              note.body.includes(`asset:${a.id}`)
            ) {
              setError(
                "当前正文或手动历史仍在引用此资源，请先保留资源，避免破坏已有内容。",
              );
              return;
            }
            try {
              await run({ type: "asset.delete", id: a.id, note });
            } catch (e) {
              setError((e as Error).message);
            }
          }}
          onInsert={() => {
            onInsert(
              `${a.type.startsWith("image/") ? "!" : ""}[${a.name.replace(/[[\]]/g, "")}](asset:${a.id})`,
            );
            onClose();
          }}
        />
      ))}
      {!assets.length && (
        <Empty>还没有附件，可选择文件，也可把图片粘贴或拖入编辑器。</Empty>
      )}
      <p className="inline-note">
        普通附件默认上限 {data!.preferences.attachmentLimit}{" "}
        MiB；正文图片单独处理。不能预览的格式仍保留原文件。
      </p>
    </Modal>
  );
}
export function History({
  note,
  onClose,
  onRestore,
}: {
  note: Note;
  onClose: () => void;
  onRestore: (
    id: string,
    version: { title: string; body: string },
  ) => Promise<void>;
}) {
  const { data } = useLibrary();
  type Entry = {
    id: string;
    title: string;
    body?: string;
    createdAt: string;
    kind?: string;
    hash?: string;
  };
  const [versions, setVersions] = useState<Entry[]>(() =>
    data!.versions.filter((v) => v.noteId === note.id),
  );
  const [selected, setSelected] = useState(""),
    [confirm, setConfirm] = useState(false),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [loading, setLoading] = useState(!demoMode);
  const url = "/notes/" + note.id + "/versions";
  useEffect(() => {
    if (demoMode) return;
    let active = true;
    setLoading(true);
    setConfirm(false);
    setSelected("");
    setVersions([]);
    void api(url)
      .then((result) => {
        if (!active) return;
        const entries = result.items.map((row: any) => {
          if (
            row.library_epoch !== note.libraryEpoch ||
            row.library_id !== note.origin?.library_id ||
            row.note_id !== note.id
          )
            throw Error("原知识库已变化，请重新打开");
          return {
            id: row.id,
            title: row.title,
            createdAt: row.created_at,
            kind: row.kind,
            hash: row.content_hash,
          };
        });
        setVersions(entries);
      })
      .catch((e) => {
        if (active) setError(e.message);
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [url, note.libraryEpoch, note.revision]);
  const v = versions.find((v) => v.id === selected);
  useEffect(() => {
    if (!v || v.body !== undefined) return;
    let active = true;
    setError("");
    void api(url + "/" + v.id)
      .then((row) => {
        if (!active) return;
        if (
          row.library_epoch !== note.libraryEpoch ||
          row.library_id !== note.origin?.library_id ||
          row.id !== v.id ||
          row.note_id !== note.id ||
          row.content_hash !== v.hash
        )
          throw Error("历史版本已变化，请重新核对");
        setVersions((prev) =>
          prev.map((item) =>
            item.id === v.id ? { ...item, body: row.markdown } : item,
          ),
        );
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [v, url, note.libraryEpoch]);
  return (
    <Modal side title="历史版本" onClose={onClose}>
      <ErrorMessage message={error} />
      {versions.map((v) => (
        <button
          className={`file-row history-row ${selected === v.id ? "chosen" : ""}`}
          key={v.id}
          onClick={() => {
            setSelected(v.id);
            setConfirm(false);
          }}
        >
          {new Date(v.createdAt).toLocaleString("zh-CN")}
          <small>
            {v.title} ·{" "}
            {v.kind === "before_restore"
              ? "恢复前保护"
              : v.kind === "protected"
                ? "保留的旧版本"
                : "手动保存"}{" "}
            · {v.hash?.slice(0, 12)}
          </small>
        </button>
      ))}
      {loading && <p role="status">正在读取历史…</p>}
      {!error && !loading && !versions.length && (
        <Empty>还没有手动版本。自动保存不会创建历史。</Empty>
      )}
      {v && v.body !== undefined && (
        <>
          <h3>{v.title}</h3>
          <p>
            当前标题为“{note.title}”，正文
            {note.body === v.body ? "相同" : "有变化"}。
          </p>
          <details>
            <summary>对照当前正文</summary>
            <pre>{note.body}</pre>
            <pre>{v.body}</pre>
          </details>
          <button
            className="text-button"
            onClick={() =>
              downloadBlob(new Blob([v.body!]), safeName(v.title) + ".md")
            }
          >
            下载此版本
          </button>
          <div className="version-preview">
            <MarkdownView body={v.body} />
          </div>
          {confirm ? (
            <div className="danger-zone">
              <p>
                将覆盖当前标题和正文，目录、标签、收藏不变。
                {!demoMode && "恢复前会把当前标题和正文另存为一个历史版本。"}
                未保存编辑不会自动成为历史。
              </p>
              <button className="secondary" onClick={() => setConfirm(false)}>
                取消
              </button>{" "}
              <button
                className="primary"
                disabled={busy}
                onClick={async () => {
                  setBusy(true);
                  try {
                    await onRestore(v.id, { title: v.title, body: v.body! });
                    onClose();
                  } catch (e) {
                    setError((e as Error).message);
                  } finally {
                    setBusy(false);
                  }
                }}
              >
                确认恢复
              </button>
            </div>
          ) : (
            <button className="secondary" onClick={() => setConfirm(true)}>
              恢复此版本
            </button>
          )}
        </>
      )}
      <p className="inline-note">
        先预览标题与正文，再确认恢复。自动保存不挤占手动版本，恢复前另存保护快照。
      </p>
    </Modal>
  );
}
export function References({
  note,
  onClose,
  onInsert,
}: {
  note: Note;
  onClose: () => void;
  onInsert: (s: string) => void;
}) {
  const { data } = useLibrary();
  const navigate = useNavigate();
  const [id, setId] = useState("");
  const [backlinks, setBacklinks] = useState<
      {
        id: string;
        title: string;
        count: number;
        revision: string;
        locations: BacklinkHit[];
      }[]
    >([]),
    [referenceError, setReferenceError] = useState("");
  useEffect(() => {
    let active = true;
    setReferenceError("");
    if (!demoMode)
      void api("/notes/" + note.id + "/backlinks")
        .then((r) => {
          if (active) setBacklinks(r.items);
        })
        .catch((e) => {
          if (active) setReferenceError(e.message);
        });
    return () => {
      active = false;
    };
  }, [note.id, note.revision]);
  return (
    <Modal side title="内部引用与反向引用" onClose={onClose}>
      <label>
        引用笔记
        <select
          className="form-input"
          value={id}
          onChange={(e) => setId(e.target.value)}
        >
          <option value="">请选择笔记</option>
          {data!.notes
            .filter((n) => n.id !== note.id)
            .map((n) => (
              <option value={n.id} key={n.id}>
                {n.title}
              </option>
            ))}
        </select>
      </label>
      <button
        className="secondary"
        disabled={!id}
        onClick={() => {
          const n = data!.notes.find((n) => n.id === id)!;
          onInsert(`[${n.title.replace(/[[\]]/g, "")}](note:${n.id})`);
          onClose();
        }}
      >
        插入引用
      </button>
      <hr />
      <h3>引用这篇笔记</h3>
      <ErrorMessage message={referenceError} />
      {demoMode
        ? data!.notes
            .filter((n) => referencedNotes(n.body).has(note.id))
            .map((n) => (
              <button key={n.id} onClick={() => navigate("/notes/" + n.id)}>
                {n.title}
              </button>
            ))
        : backlinks.map((n) => (
            <section key={n.id}>
              <strong>
                {n.title} · {n.count} 处
              </strong>
              {n.locations.map((m) => (
                <button
                  key={m.line + ":" + m.column}
                  className="file-row history-row"
                  onClick={() => {
                    onClose();
                    navigate(backlinkURL(n.id, n.revision, m));
                  }}
                >
                  {m.heading} · 第 {m.line} 行 · {m.excerpt}
                </button>
              ))}
            </section>
          ))}
    </Modal>
  );
}
function DemoAnalysis({ note, onClose }: { note: Note; onClose: () => void }) {
  const { data, run } = useLibrary();
  const [result, setResult] = useState(false),
    [busy, setBusy] = useState(false),
    [tag, setTag] = useState(false),
    [error, setError] = useState("");
  const [revision] = useState(note.revision);
  const stale =
    data!.notes.find((n) => n.id === note.id)?.revision !== revision;
  return (
    <Inspector title="分析当前笔记" onClose={onClose}>
      <span className="tag">分析前确认</span>
      <p>范围：当前笔记的标题和正文</p>
      <p>结果：摘要、关键词、目录及标签建议。不会改写正文。</p>
      <p>服务：{demoMode ? "Mock · 演示分析" : "当前已配置服务"}</p>
      <ErrorMessage message={error} />
      {!result ? (
        <button
          className="primary"
          disabled={busy}
          onClick={async () => {
            setBusy(true);
            try {
              if (!demoMode) {
                await request("/ai/analyses", {
                  method: "POST",
                  body: JSON.stringify({
                    note_id: note.id,
                    source_revision: note.revision,
                  }),
                });
                setError("分析请求已提交，请通过后端任务接口读取结果。");
              } else setResult(true);
            } catch (e) {
              setError((e as Error).message);
            } finally {
              setBusy(false);
            }
          }}
        >
          确认分析当前笔记
        </button>
      ) : (
        <>
          <hr />
          <p className="inline-note">以下为 Mock 结果，未调用模型。</p>
          <h3>摘要</h3>
          <p>
            {note.body
              .replace(/^#.*\n/, "")
              .trim()
              .slice(0, 120) || "当前笔记还没有正文。"}
          </p>
          <h3>标签建议</h3>
          <label className="checkline">
            <input
              type="checkbox"
              checked={tag}
              onChange={(e) => setTag(e.target.checked)}
            />{" "}
            添加标签：知识管理
          </label>
          {stale && (
            <ErrorMessage message="笔记已变化，这份建议已过期，请关闭后重新分析。" />
          )}
          <button
            className="primary"
            disabled={!tag || stale}
            onClick={async () => {
              try {
                await run({
                  type: "note.meta",
                  original: note,
                  id: note.id,
                  patch: { tags: [...new Set([...note.tags, "知识管理"])] },
                });
                onClose();
              } catch (e) {
                setError((e as Error).message);
              }
            }}
          >
            应用勾选建议
          </button>
        </>
      )}
    </Inspector>
  );
}

export function Analysis(props: {
  note: Note;
  onClose: () => void;
  onInsert?: (text: string) => void;
}) {
  return demoMode ? <DemoAnalysis {...props} /> : <ServerAnalysis {...props} />;
}

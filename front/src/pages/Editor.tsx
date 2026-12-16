import { rememberTaskSource } from "../data/tasks";
import { NoteTasks } from "../components/NoteTasks";
import { registerPendingEditor } from "../data/pending-editor";
import { exportServer, uploadServer } from "../data/server";
import { copyPastedAssets } from "../lib/asset-copy";
import { useEffect, useRef, useState, lazy, Suspense } from "react";
import { useParams, useSearchParams, useNavigate } from "react-router-dom";
import { useLibrary } from "../data/context";
import {
  putDraft,
  getDraft,
  clearDraft,
  demoMode,
  uploadAsset,
} from "../data/repository";
import { type Note } from "../data/types";
import { folderPath } from "../lib/domain";
import { exportNote, downloadBlob, safeName } from "../lib/export";
import {
  PageHead,
  ErrorMessage,
  Empty,
  Icon,
  AnchoredMenu,
} from "../components/Primitives";
import {
  SelectionRewrite,
  type EditorSelection,
} from "../components/SelectionRewrite";
import { ensureServerNote } from "../data/server";
import { SourceWatch } from "../components/SourceWatch";
import { SourceEditor } from "../components/SourceEditor";
import { MarkdownView } from "../components/MarkdownView";
import {
  Attachments,
  History,
  Analysis,
  References,
} from "../components/EditorPanels";
import { FolderTree } from "../components/FolderTree";
import {
  ResizeHandle,
  usePanelWidth,
  useAvailableWidth,
} from "../components/ResizeHandle";
import { NoteActions } from "../components/NoteActions";
const RichEditor = lazy(() =>
  import("../components/RichEditor").then((m) => ({ default: m.RichEditor })),
);
export function Editor() {
  const { id } = useParams();
  const [treeOpen, setTreeOpen] = useState(
    () => !window.matchMedia("(max-width: 1100px)").matches,
  );
  useEffect(() => {
    const media = window.matchMedia("(max-width: 1100px)");
    const update = () => setTreeOpen(!media.matches);
    media.addEventListener("change", update);
    return () => media.removeEventListener("change", update);
  }, []);
  const availableWidth = useAvailableWidth(".workspace");
  const [width, setWidth] = usePanelWidth(
    "editor.folders",
    200,
    150,
    Math.max(150, Math.min(360, availableWidth - 544)),
  );
  const assistantActive = useRef(false);
  const treeBeforeAssistant = useRef(treeOpen);
  const assistantChanged = (open: boolean) => {
    if (open && !assistantActive.current) {
      treeBeforeAssistant.current = treeOpen;
      if (availableWidth < 1400) setTreeOpen(false);
    }
    if (!open && assistantActive.current)
      setTreeOpen(treeBeforeAssistant.current && window.innerWidth > 1100);
    assistantActive.current = open;
  };
  const { data, replace } = useLibrary();
  const [loadError, setLoadError] = useState("");
  const note = data!.notes.find((n) => n.id === id);
  useEffect(() => {
    if (!demoMode && note?.bodyLoaded === false) {
      let active = true;
      setLoadError("");
      void ensureServerNote(note.id)
        .then((d) => {
          if (active) {
            replace(d);
            setLoadError("");
          }
        })
        .catch((e) => {
          if (active) setLoadError(e.message);
        });
      return () => {
        active = false;
      };
    }
  }, [id, note?.bodyLoaded]);
  if (note?.bodyLoaded === false)
    return (
      <section className="content-panel">
        <p>{loadError || "正在读取正文…"}</p>
        {loadError && (
          <button
            className="secondary"
            onClick={() => {
              setLoadError("");
              void ensureServerNote(note.id)
                .then(replace)
                .catch((e) => setLoadError(e.message));
            }}
          >
            联网后重试读取
          </button>
        )}
      </section>
    );

  return note ? (
    <>
      <button
        className="text-button editor-tree-toggle"
        onClick={() => setTreeOpen(!treeOpen)}
        aria-expanded={treeOpen}
      >
        {treeOpen ? "收起目录" : "展开目录"}
      </button>
      <div
        className={`editor-layout ${treeOpen ? "" : "tree-hidden"} ${availableWidth < 720 ? "compact-tree" : ""}`}
        style={{
          gridTemplateColumns: treeOpen
            ? `${width}px 6px minmax(0,1fr)`
            : "0px 0px minmax(0,1fr)",
        }}
      >
        <aside className="editor-folders">
          <FolderTree
            key={note.section}
            section={note.section}
            currentId={note.folderId || "root"}
            currentNoteId={note.id}
          />
        </aside>
        <ResizeHandle
          label="调整编辑页目录宽度"
          value={width}
          onChange={setWidth}
          min={150}
          max={360}
          reset={200}
        />
        <NoteEditor
          key={`${note.libraryEpoch || "demo"}:${id}`}
          note={note}
          onAssistantChange={assistantChanged}
        />
      </div>
    </>
  ) : (
    <section className="content-panel glass">
      <Empty>这篇笔记不存在或已经被删除。</Empty>
    </section>
  );
}
function NoteEditor({
  note,
  onAssistantChange,
}: {
  note: Note;
  onAssistantChange: (open: boolean) => void;
}) {
  const { data, run, notify, replace } = useLibrary();
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const [rewriteSelection, setRewriteSelection] =
    useState<EditorSelection | null>(null);
  const [title, setTitle] = useState(note.title),
    [body, setBody] = useState(note.body),
    [mode, setMode] = useState<"source" | "read" | "split" | "rich">("source"),
    [panel, setPanel] = useState(""),
    [status, setStatus] = useState(
      demoMode ? "已保存在此浏览器 · 演示数据" : "已保存到本地服务",
    ),
    [error, setError] = useState(""),
    [composing, setComposing] = useState(false),
    [busy, setBusy] = useState(false),
    [richKey, setRichKey] = useState(0),
    [compact, setCompact] = useState(false);
  const [favoriteBusy, setFavoriteBusy] = useState(false);
  const [toolsOpen, setToolsOpen] = useState(false);
  const toolsButton = useRef<HTMLButtonElement>(null);
  const [writingWidth, setWritingWidth] = useState(900);
  const [previewWidth, setPreviewWidth] = usePanelWidth(
    "editor.preview",
    380,
    240,
    Math.max(240, writingWidth - 280),
  );
  const [recoveredDraft, setRecoveredDraft] = useState<{
    title: string;
    body: string;
  } | null>(null);
  useEffect(() => {
    if (note.libraryEpoch === data?.taskScope?.library_epoch)
      rememberTaskSource("note", data?.taskScope, note.id);
  }, [note.id, note.libraryEpoch, data?.taskScope]);
  const selectionLocked = useRef(false);
  useEffect(() => {
    selectionLocked.current = !!panel;
  }, [panel]);
  const sourceInsert = useRef<((text: string) => void) | null>(null);
  const richInsert = useRef<((text: string) => void) | null>(null);
  const richSelection = useRef<{ from: number; to: number }>({
    from: 0,
    to: 0,
  });
  const uploadController = useRef<AbortController | undefined>(undefined);
  const [uploadProgress, setUploadProgress] = useState("");
  useEffect(() => () => uploadController.current?.abort(), []);
  const dirty = useRef(false),
    seq = useRef(0),
    timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined),
    draftTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined),
    queue = useRef<Promise<unknown>>(Promise.resolve()),
    mounted = useRef(true),
    current = useRef({ title, body });
  current.current = { title, body };
  const saveRef = useRef<(manual: boolean) => Promise<void>>(null!);
  const save = async (manual: boolean) => {
    clearTimeout(timer.current);
    clearTimeout(draftTimer.current);
    if (composing) return;
    if (!manual && !dirty.current) return;
    const payload = { ...current.current };
    const version = seq.current;
    setBusy(true);
    setStatus("正在保存");
    const operation = queue.current
      .catch(() => {})
      .then(async () => {
        await run({
          type: "note.content",
          id: note.id,
          libraryEpoch: note.libraryEpoch,
          ...payload,
          manual,
        });
        if (seq.current === version) {
          dirty.current = false;
          await clearDraft(note.id, note.libraryEpoch);
          if (mounted.current) {
            setStatus(
              demoMode
                ? manual
                  ? "已保存在此浏览器，并留下手动版本"
                  : "已保存在此浏览器"
                : manual
                  ? "已保存，并留下手动版本"
                  : "已保存到本地服务",
            );
            setError("");
          }
        }
      });
    queue.current = operation;
    try {
      await operation;
    } catch (e) {
      try {
        await putDraft(
          note.id,
          current.current.title,
          current.current.body,
          note.libraryEpoch,
        );
        if (mounted.current) setStatus("已保存在此浏览器，等待连接恢复");
      } catch {
        if (mounted.current) setStatus("当前更改尚未持久保存");
      }
      if (mounted.current) setError((e as Error).message);
    } finally {
      if (mounted.current) setBusy(false);
    }
  };
  saveRef.current = save;
  useEffect(() => {
    mounted.current = true;
    let active = true;
    getDraft(note.id, note.libraryEpoch)
      .then((draft) => {
        if (
          active &&
          draft &&
          !dirty.current &&
          (draft.body !== note.body || draft.title !== note.title)
        ) {
          if ("recovered" in draft && draft.recovered) {
            setRecoveredDraft(draft);
            return;
          }
          setTitle(draft.title);
          setBody(draft.body);
          current.current = { title: draft.title, body: draft.body };
          dirty.current = true;
          setStatus("已恢复此浏览器中的草稿");
          timer.current = setTimeout(() => void saveRef.current(false), 3000);
        }
      })
      .catch(() => setError("无法读取浏览器草稿，请检查浏览器存储权限"));
    return () => {
      active = false;
      mounted.current = false;
      clearTimeout(timer.current);
      clearTimeout(draftTimer.current);
      if (dirty.current)
        void putDraft(
          note.id,
          current.current.title,
          current.current.body,
          note.libraryEpoch,
        ).catch(() => {});
    };
  }, [note.id]);
  useEffect(() => {
    if (dirty.current) {
      if (
        current.current.title === note.title &&
        current.current.body === note.body
      ) {
        dirty.current = false;
        setStatus(demoMode ? "已保存在此浏览器" : "已保存到本地服务");
        setError("");
      }
      return;
    }
    if (
      current.current.title !== note.title ||
      current.current.body !== note.body
    ) {
      setTitle(note.title);
      setBody(note.body);
      current.current = { title: note.title, body: note.body };
      setRichKey((k) => k + 1);
      setStatus("已接收服务端更新");
    }
  }, [note.revision, note.title, note.body]);
  const edit = (next: { title: string; body: string }) => {
    current.current = next;
    setTitle(next.title);
    setBody(next.body);
    dirty.current = true;
    seq.current++;
    setStatus("有未保存更改");
    clearTimeout(draftTimer.current);
    {
      const v = seq.current;
      void putDraft(note.id, next.title, next.body, note.libraryEpoch)
        .then(() => {
          if (mounted.current && dirty.current && v === seq.current)
            setStatus("已保存在此浏览器");
        })
        .catch(() => {
          if (mounted.current) {
            setStatus("当前更改尚未持久保存");
            setError("浏览器存储不可用，请复制或下载草稿。");
          }
        });
    }
    clearTimeout(timer.current);
    if (!composing)
      timer.current = setTimeout(() => void saveRef.current(false), 3000);
  };
  useEffect(() => {
    if (composing) clearTimeout(timer.current);
    else if (dirty.current) {
      clearTimeout(timer.current);
      timer.current = setTimeout(() => void saveRef.current(false), 3000);
    }
  }, [composing]);
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if (
        !e.defaultPrevented &&
        (e.metaKey || e.ctrlKey) &&
        e.key.toLowerCase() === "s"
      ) {
        e.preventDefault();
        void saveRef.current(true);
      }
    };
    const leave = (e: BeforeUnloadEvent) => {
      if (dirty.current) {
        e.preventDefault();
        e.returnValue = "";
      }
    };
    const online = () => {
      if (dirty.current) void saveRef.current(false);
    };
    window.addEventListener("keydown", key);
    window.addEventListener("beforeunload", leave);
    window.addEventListener("online", online);
    const vv = window.visualViewport;
    const resize = () => {
      document.body.classList.toggle(
        "keyboard-open",
        !!vv && window.innerHeight - vv.height > 150,
      );
      setCompact(
        (document.querySelector(".writing-grid")?.clientWidth || 1000) < 720,
      );
    };
    vv?.addEventListener("resize", resize);
    window.addEventListener("resize", resize);
    resize();
    return () => {
      window.removeEventListener("keydown", key);
      window.removeEventListener("beforeunload", leave);
      window.removeEventListener("online", online);
      vv?.removeEventListener("resize", resize);
      window.removeEventListener("resize", resize);
      document.body.classList.remove("keyboard-open");
    };
  }, []);
  const insert = (text: string) => {
    if (mode !== "rich" && sourceInsert.current) {
      sourceInsert.current(text);
      setMode("source");
    } else if (mode === "rich" && richInsert.current) {
      richInsert.current(text);
    } else {
      const { from, to } = richSelection.current;
      const body = current.current.body;
      edit({
        ...current.current,
        body: body.slice(0, from) + text + body.slice(to),
      });
      setRichKey((k) => k + 1);
    }
  };
  const files = async (files: File[]) => {
    uploadController.current?.abort();
    const request = new AbortController();
    uploadController.current = request;
    for (const file of files) {
      setStatus(`正在保存 ${file.name}`);
      try {
        setUploadProgress(`${file.name}：准备上传`);
        const next = await uploadAsset(
          note.id,
          file,
          {
            signal: request.signal,
            onProgress: (sent, total) =>
              setUploadProgress(
                `${file.name}：${Math.round((sent / Math.max(1, total)) * 100)}%`,
              ),
          },
          note.libraryEpoch,
        );
        replace(next);
        const a = next.assets.find((a) => a.id === next.uploadedAssetId);
        if (!a) throw Error("服务未返回新附件，请刷新后检查");
        if (a.type.startsWith("image/"))
          insert(`![${a.name.replace(/[[\]]/g, "")}](asset:${a.id})`);
        setStatus("文件已保存");
      } catch (e) {
        setError(`${file.name}：${(e as Error).message}`);
        if (request.signal.aborted) break;
      }
    }
    if (uploadController.current === request) setUploadProgress("");
  };
  useEffect(() => {
    const grid = document.querySelector(".writing-grid");
    if (!grid) return;
    const observer = new ResizeObserver((entries) => {
      if (entries[0].contentRect.width === 0) return;
      setWritingWidth(entries[0].contentRect.width);
      const narrow = entries[0].contentRect.width < 720;
      setCompact(narrow);
      if (narrow && mode === "split") {
        setMode("source");
        notify("窗口较窄，已切换为编辑");
      }
    });
    observer.observe(grid);
    return () => observer.disconnect();
  }, [mode]);
  const changeMode = (m: typeof mode) => {
    if (m === "split" && compact) {
      setMode("source");
      notify("窗口较窄，已切换为编辑；放大后可再次打开分栏");
      return;
    }
    if (m === "rich") setRichKey((k) => k + 1);
    setMode(m);
  };
  const paste = async (text: string) =>
    copyPastedAssets(text, async (id) => {
      const asset = data!.assets.find((a) => a.id === id);
      if (!asset) throw Error("资源尚未加载或已删除，请刷新后重新粘贴。");
      if (asset.noteId === note.id) return id;
      let blob = asset.blob;
      if (!blob) {
        const response = await fetch(`/api/v1/assets/${id}/download`);
        if (!response.ok) throw Error("源资源不可读取，未插入失效引用。");
        blob = await response.blob();
      }
      const file = new File([blob], asset.name, { type: asset.type });
      const next = demoMode
        ? await uploadAsset(note.id, file)
        : await uploadServer(note.id, file, note.libraryEpoch);
      replace(next);
      return next.uploadedAssetId;
    });
  useEffect(() => {
    if (new URLSearchParams(location.search).get("analysis") === "1")
      setPanel("analysis");
  }, []);
  const analyze = () =>
    void save(false)
      .then(() => {
        if (dirty.current) throw Error("请先保存正文，再进行分析");
        setPanel("analysis");
      })
      .catch((e) => setError(e.message));
  const editorRegion = useAvailableWidth(".note-editor-with-assistant");
  const [assistantWidth, setAssistantWidth] = usePanelWidth(
    "note.assistant",
    380,
    320,
    Math.min(560, Math.max(320, editorRegion - 568)),
  );
  const assistantOpen = panel === "analysis" || panel === "rewrite";
  const assistantPage = assistantOpen && editorRegion < 900;
  const assistantCallback = useRef(onAssistantChange);
  assistantCallback.current = onAssistantChange;
  useEffect(() => {
    assistantCallback.current(assistantOpen);
  }, [assistantOpen]);
  useEffect(
    () =>
      registerPendingEditor(note.id, async () => {
        await saveRef.current(false);
        if (dirty.current) throw Error("请先完成输入并保存正文，再进行此操作");
      }),
    [note.id],
  );
  return (
    <div
      className={`note-editor-with-assistant ${assistantOpen ? "assistant-open" : ""} ${assistantPage ? "inspector-page" : ""}`}
      style={{
        gridTemplateColumns:
          assistantOpen && !assistantPage
            ? `minmax(0,1fr) 6px ${assistantWidth}px`
            : "minmax(0,1fr)",
      }}
    >
      <article
        className="content-panel editor-detail glass"
        onPointerDownCapture={(e) => {
          if ((e.target as Element).closest("[data-note-panel]"))
            selectionLocked.current = true;
        }}
      >
        <PageHead
          kicker="WRITE & THINK"
          title={
            <input
              className="title-input"
              aria-label="笔记标题"
              value={title}
              onCompositionStart={() => setComposing(true)}
              onCompositionEnd={() => setComposing(false)}
              onChange={(e) =>
                edit({ ...current.current, title: e.target.value })
              }
            />
          }
          description={
            <>
              <span className="note-path">
                <button
                  onClick={() =>
                    navigate(
                      `/sections/${note.section}/folders/${note.folderId || "root"}`,
                    )
                  }
                >
                  {folderPath(data!.folders, note.folderId, note.section)}
                </button>
              </span>
              {note.tags.length > 0 && ` · ${note.tags.join("、")}`}
            </>
          }
          action={
            <div className="action-row">
              {note.section !== "inbox" && (
                <button
                  className={`secondary ${note.favorite ? "chosen" : ""}`}
                  aria-label={note.favorite ? "取消收藏" : "收藏笔记"}
                  aria-pressed={note.favorite}
                  disabled={favoriteBusy}
                  onClick={async () => {
                    setFavoriteBusy(true);
                    setError("");
                    try {
                      await run({
                        type: "note.meta",
                        id: note.id,
                        patch: { favorite: !note.favorite },
                      });
                      notify(
                        note.favorite ? "已取消收藏" : "已加入本分区收藏夹",
                      );
                    } catch (e) {
                      setError((e as Error).message);
                    } finally {
                      setFavoriteBusy(false);
                    }
                  }}
                >
                  {note.favorite ? "★ 已收藏" : "☆ 收藏"}
                </button>
              )}
              <button
                className="primary"
                disabled={busy || composing}
                onClick={() => void save(true)}
                title="当前内容会自动保存；点击另留一个可恢复的版本"
              >
                {busy ? "正在保存" : "创建历史版本"}
              </button>
            </div>
          }
        />
        {!demoMode && <SourceWatch note={note} />}
        <div className="editor-toolbar">
          <div className="segmented" role="tablist" aria-label="编辑模式">
            {(["rich", "source", "read", "split"] as const).map((m, i) => (
              <button
                key={m}
                role="tab"
                aria-selected={mode === m}
                className={mode === m ? "selected" : ""}
                onClick={() => changeMode(m)}
              >
                {["富文本", "Markdown", "预览", "分栏"][i]}
              </button>
            ))}
          </div>
          <div className="action-row">
            <button
              className="secondary"
              disabled={busy || composing}
              onClick={analyze}
            >
              AI 归类
            </button>
            {!demoMode && (
              <button
                className="secondary"
                data-note-panel
                onClick={() => setPanel("rewrite")}
              >
                整理选段
              </button>
            )}
            {writingWidth >= 840 && (
              <>
                <button
                  className="secondary"
                  data-note-panel
                  onClick={() => setPanel("attachments")}
                >
                  附件 {data!.assets.filter((a) => a.noteId === note.id).length}
                </button>
                <button
                  className="secondary"
                  onClick={() => setPanel("history")}
                >
                  版本历史
                </button>
              </>
            )}
            <button
              ref={toolsButton}
              className="secondary"
              aria-label="笔记更多操作"
              title="笔记工具与更多操作"
              aria-haspopup="menu"
              aria-expanded={toolsOpen}
              onClick={() => setToolsOpen(!toolsOpen)}
            >
              导出与更多 <Icon name="more" />
            </button>
          </div>
        </div>
        {toolsOpen && toolsButton.current && (
          <AnchoredMenu
            anchor={toolsButton.current}
            label="笔记工具"
            onClose={() => setToolsOpen(false)}
          >
            <button
              role="menuitem"
              data-note-panel
              onClick={() => setPanel("attachments")}
            >
              附件 {data!.assets.filter((a) => a.noteId === note.id).length}
            </button>
            <button role="menuitem" onClick={() => setPanel("history")}>
              版本历史
            </button>
            <button
              role="menuitem"
              disabled={busy || composing}
              onClick={analyze}
            >
              AI 归类
            </button>
            <button
              role="menuitem"
              onClick={() =>
                void (
                  demoMode
                    ? exportNote({ ...note, title, body }, data!)
                    : save(false).then(() => {
                        if (dirty.current)
                          throw Error("保存尚未成功，请联网后重试导出");
                        return exportServer(note.id);
                      })
                ).catch((e) => setError(e.message))
              }
            >
              导出 Markdown
            </button>
            <button
              role="menuitem"
              onClick={() => {
                if (!demoMode) {
                  void save(false)
                    .then(() => {
                      if (dirty.current)
                        throw Error("保存尚未成功，请联网后重试导出");
                      return exportServer(note.id, true);
                    })
                    .catch((e) => setError(e.message));
                  return;
                }
                setMode("read");
                setTimeout(() => window.print(), 300);
              }}
            >
              导出 PDF
            </button>
            <button role="menuitem" onClick={() => setPanel("tasks")}>
              关联事项
            </button>
            <button role="menuitem" onClick={() => setPanel("meta")}>
              移动、标签与删除
            </button>
          </AnchoredMenu>
        )}
        {note.archivedAt && (
          <p className="inline-note">这篇笔记已归档，仍可阅读和编辑。</p>
        )}
        <ErrorMessage message={error} />
        {uploadProgress && (
          <p role="status">
            {uploadProgress}{" "}
            <button onClick={() => uploadController.current?.abort()}>
              取消上传
            </button>
          </p>
        )}
        {recoveredDraft && (
          <div className="inline-note">
            发现此浏览器先前留下的草稿，请核对后恢复。
            <button
              onClick={() => {
                edit(recoveredDraft);
                setRecoveredDraft(null);
              }}
            >
              恢复此草稿
            </button>
            <button
              onClick={() => {
                downloadBlob(
                  new Blob([recoveredDraft.body], { type: "text/markdown" }),
                  safeName(recoveredDraft.title) + "-草稿.md",
                );
              }}
            >
              下载草稿
            </button>
            <button onClick={() => setRecoveredDraft(null)}>暂不恢复</button>
          </div>
        )}
        <div
          className="writing-grid"
          onCompositionStart={() => setComposing(true)}
          onCompositionEnd={() => setComposing(false)}
          data-mode={mode}
          style={
            {
              gridTemplateColumns:
                mode === "split"
                  ? `minmax(0,1fr) 6px ${previewWidth}px`
                  : undefined,
              columnGap: mode === "split" ? 0 : undefined,
              "--reading-size": `${data!.preferences.fontSize}px`,
              "--reading-width": `${data!.preferences.readingWidth}px`,
            } as React.CSSProperties
          }
        >
          {mode === "rich" ? (
            <Suspense fallback={<p>正在加载富文本编辑器…</p>}>
              <RichEditor
                key={richKey}
                initial={body}
                onReady={(fn) => {
                  richInsert.current = fn;
                }}
                onFiles={(f) => void files(f)}
                onPaste={paste}
                onError={setError}
                onSelection={(from, to) => {
                  if (!selectionLocked.current) {
                    richSelection.current = { from, to };
                    setRewriteSelection(
                      to > from
                        ? {
                            from,
                            to,
                            text: current.current.body.slice(from, to),
                            prefix: current.current.body.slice(0, from),
                          }
                        : null,
                    );
                  }
                }}
                onChange={(body) => edit({ ...current.current, body })}
              />
            </Suspense>
          ) : (
            <>
              <SourceEditor
                onSelectionChange={setRewriteSelection}
                value={body}
                onChange={(body) => edit({ ...current.current, body })}
                onComposition={setComposing}
                onSave={() => void save(true)}
                highlight={params.get("highlight") || undefined}
                onFiles={(f) => void files(f)}
                onPaste={paste}
                onReady={(fn) => {
                  sourceInsert.current = fn;
                }}
                onError={setError}
              />
              {mode === "split" && (
                <ResizeHandle
                  label="调整编辑与预览宽度"
                  value={previewWidth}
                  onChange={setPreviewWidth}
                  min={240}
                  max={Math.max(240, writingWidth - 280)}
                  reverse
                  reset={380}
                />
              )}
              <div className="reading-block">
                <MarkdownView body={body} />
              </div>
            </>
          )}
        </div>
        <div className="savebar">
          <span role="status">{status}</span>
          <div className="action-row">
            <button
              className="text-button"
              data-note-panel
              onClick={() => setPanel("references")}
            >
              内部引用
            </button>
            {error && (
              <button
                className="text-button"
                onClick={() =>
                  downloadBlob(
                    new Blob([body], { type: "text/markdown" }),
                    safeName(title) + "-草稿.md",
                  )
                }
              >
                下载草稿
              </button>
            )}
          </div>
        </div>
        {panel === "attachments" && (
          <Attachments
            note={{ ...note, body }}
            onClose={() => setPanel("")}
            onInsert={insert}
          />
        )}{" "}
        {panel === "history" && (
          <History
            note={note}
            onClose={() => setPanel("")}
            onRestore={async (id) => {
              clearTimeout(timer.current);
              clearTimeout(draftTimer.current);
              await queue.current.catch(() => {});
              const v = data!.versions.find((v) => v.id === id)!;
              await run({
                type: "history.restore",
                id: note.id,
                versionId: id,
              });
              seq.current++;
              dirty.current = false;
              setTitle(v.title);
              setBody(v.body);
              current.current = { title: v.title, body: v.body };
              await clearDraft(note.id, note.libraryEpoch);
              setStatus(
                demoMode ? "已在此浏览器恢复所选版本" : "已恢复所选版本",
              );
              setRichKey((k) => k + 1);
              setMode("source");
            }}
          />
        )}
        {panel === "references" && (
          <References
            note={note}
            onClose={() => setPanel("")}
            onInsert={insert}
          />
        )}{" "}
        {panel === "tasks" && (
          <NoteTasks key={note.id} note={note} onClose={() => setPanel("")} />
        )}
        {panel === "meta" && (
          <NoteActions note={note} onClose={() => setPanel("")} />
        )}
      </article>
      {assistantOpen && !assistantPage && (
        <ResizeHandle
          label="调整笔记助手宽度"
          value={assistantWidth}
          onChange={setAssistantWidth}
          min={320}
          max={Math.min(560, Math.max(320, editorRegion - 568))}
          reverse
          reset={380}
        />
      )}
      {panel === "rewrite" && (
        <SelectionRewrite
          note={note}
          selection={rewriteSelection}
          onClose={() => setPanel("")}
        />
      )}
      {panel === "analysis" && (
        <Analysis
          onInsert={insert}
          note={{ ...note, title, body }}
          onClose={() => setPanel("")}
        />
      )}{" "}
    </div>
  );
}

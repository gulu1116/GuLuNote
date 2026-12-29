import "../styles/note-workspace.css";
import { WritingPanel, useSprint } from "../writing/Panel";
import { rememberNote } from "../resources/model";
import { EditorActions } from "../captures";
import { PropertiesPanel } from "../components/PropertiesPanel";
import { rememberTaskSource } from "../data/tasks";
import { NoteTasks } from "../components/NoteTasks";
import { backlinkRange } from "../lib/backlink";
import { StructureHistory } from "../components/StructureHistory";
import { BodyHistory } from "../lib/body-history";
import { NoteTools } from "../components/WorkspaceTools";
import { WritingMenu } from "../components/WritingMenu";
import { type WritingCommand } from "../lib/writing-commands";
import {
  anchor,
  marker,
  placeholders,
  replaceAnchor,
  type UploadAnchor,
} from "../data/upload-anchor";
import { protectAssets, resolveUploadSlot } from "../data/server";
import { capabilities } from "../data/session";
import { local } from "../data/note-cache";
import { isNetworkError } from "../lib/network-errors";
import {
  editorSyncState,
  openEditor,
  persist,
  localInput,
  cancelledInput,
  discardDraft,
  type Draft,
} from "../data/edit-session";
import { previewRestore, resolveCreated } from "../data/server";
import { useBlocker, useLocation } from "react-router-dom";
import { uid } from "../data/types";
import { copyText } from "../lib/clipboard";
import { ask } from "../lib/confirm";
import {
  prepareLeave,
  inputGuard,
  checkNavigation,
  registerLeaveGuard,
  registerPendingEditor,
} from "../data/pending-editor";
import { exportServer, uploadServer } from "../data/server";
import { readAssetInfo } from "../data/listing";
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
  const missing = !!id && !note && !!data!.listingGeneration;
  useEffect(() => {
    if (!demoMode && note && note.bodyLoaded !== false) rememberNote(note.id);
  }, [note?.id, note?.bodyLoaded]);
  useEffect(() => {
    if (!demoMode && (missing || note?.bodyLoaded === false)) {
      let active = true;
      setLoadError("");
      void ensureServerNote(id!)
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
  }, [id, note?.bodyLoaded, missing]);
  if (missing || note?.bodyLoaded === false)
    return (
      <section className="content-panel">
        <p>{loadError || "正在读取正文…"}</p>
        {loadError && (
          <button
            className="secondary"
            onClick={() => {
              setLoadError("");
              void ensureServerNote(id!)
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
      <Empty>当前无法读取原笔记，请刷新或从同步与草稿取回输入。</Empty>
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
  const { data, run, notify, replace, error: libraryError } = useLibrary();
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const [rewriteSelection, setRewriteSelection] =
    useState<EditorSelection | null>(null);
  const [title, setTitle] = useState(note.title),
    [body, setBody] = useState(note.body),
    // 只在打开笔记时决定初始模式。定位链接依赖 Markdown 原文的字符位置。
    [mode, setMode] = useState<"source" | "read" | "split" | "rich">(() =>
      note.body.trim() &&
      !params.get("highlight") &&
      !params.has("line") &&
      !params.has("column")
        ? "read"
        : "source",
    ),
    [panel, setPanel] = useState(params.has("asset") ? "attachments" : ""),
    [mergeText, setMergeText] = useState<string | null>(null),
    [status, setStatus] = useState(
      demoMode ? "已保存在此浏览器 · 演示数据" : "已保存到本地服务",
    ),
    [error, setError] = useState(""),
    [composing, updateComposing] = useState(false),
    [busy, setBusy] = useState(false),
    [richKey, setRichKey] = useState(0),
    [compact, setCompact] = useState(false);
  const locationKey = useLocation().key;
  const request = params.has("column")
    ? locationKey + ":" + params.toString()
    : "";
  const consumed = useRef<{
    key: string;
    invalid: boolean;
    source: string;
  } | null>(null);
  const fresh = !!request && request !== consumed.current?.key;
  const hit = !fresh
    ? undefined
    : body === note.body
      ? backlinkRange(body, String(note.revision), params)
      : null;
  const expired = fresh
    ? hit === null
    : !!request &&
      (consumed.current?.invalid ||
        consumed.current?.source !== note.body ||
        params.get("rev") !== String(note.revision));
  const [favoriteBusy, setFavoriteBusy] = useState(false);
  const [command, setCommand] = useState<WritingCommand>();
  const [toolsOpen, setToolsOpen] = useState(false);
  const toolsButton = useRef<HTMLButtonElement>(null);
  const titleRef = useRef<HTMLInputElement>(null);
  useEffect(() => {
    // 新建的空白笔记直接从标题开始输入，占位标题会被整体选中。
    if (
      note.title === "未命名笔记" &&
      !note.body &&
      !request &&
      !params.has("asset") &&
      !params.has("highlight")
    )
      titleRef.current?.focus({ preventScroll: true });
  }, [note.id]);
  const [writingWidth, setWritingWidth] = useState(900);
  const [previewWidth, setPreviewWidth] = usePanelWidth(
    "editor.preview",
    380,
    240,
    Math.max(240, writingWidth - 280),
  );
  const [recoveredDraft, setRecoveredDraft] = useState<
    | (Partial<Draft> & {
        title: string;
        body: string;
      })
    | null
  >(null);
  useEffect(() => {
    if (note.libraryEpoch === data?.taskScope?.library_epoch)
      rememberTaskSource("note", data?.taskScope, note.id);
  }, [note.id, note.libraryEpoch, data?.taskScope]);
  const writing = !demoMode && !!data?.preferences.writingEnabled;
  const sprint = useSprint(note.id, writing, body);
  const draftDrop = useRef<((draft: string, pos: number) => void) | null>(null);
  const selectionLocked = useRef(false);
  useEffect(() => {
    selectionLocked.current = !!panel && panel !== "writing";
  }, [panel]);
  const sourceInsert = useRef<((text: string) => void) | null>(null);
  const richInsert = useRef<((text: string) => void) | null>(null);
  const history = useRef(new BodyHistory());
  const hasRange = useRef(false);
  const richSelection = useRef<{ from: number; to: number }>({
    from: 0,
    to: 0,
  });
  // The route identifies a positioning request, not an enduring selection.
  // Commit consumption after render so abandoned renders can't swallow a hit.
  useEffect(() => {
    consumed.current = request
      ? { key: request, invalid: expired, source: note.body }
      : null;
    if (!fresh) return;
    if (!hit) setRewriteSelection(null);
    hasRange.current = !!hit;
    richSelection.current = hit ?? { from: 0, to: 0 };
    if (hit && (mode === "rich" || mode === "read")) setMode("source");
  }, [request, expired, note.body]);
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
  const [initial] = useState(() => openEditor(note));
  const session = useRef(initial);
  const durable = useRef(Promise.resolve(true));
  const [unsafe, setUnsafe] = useState(false);
  const [conflict, setConflict] = useState(false);
  const pinQueue = useRef(Promise.resolve());
  const lastPins = useRef("");
  const holdOriginals = (text: string) => {
    if (demoMode) return;
    const active = session.current;
    const pins = [
      active.writer,
      ...(text.match(/asset:[0-9a-f-]{36}/gi) || []),
    ].join(",");
    if (lastPins.current === pins) return;
    lastPins.current = pins;
    pinQueue.current = pinQueue.current
      .then(() => protectAssets(note.id, active))
      .catch(() => {
        lastPins.current = "";
        if (mounted.current && session.current === active)
          setError("离线原件占用尚未确认，请勿清理原件");
      });
  };
  useEffect(() => {
    const hold = () => holdOriginals(current.current.body);
    hold();
    window.addEventListener("online", hold);
    return () => window.removeEventListener("online", hold);
  }, [note.id]);
  useEffect(() => {
    if (panel === "attachments") lastPins.current = "";
  }, [panel]);
  const saveRef = useRef<(manual: boolean) => Promise<void>>(null!);
  const verifyLocal = async () => {
    if (demoMode) return true;
    const active = session.current,
      version = seq.current;
    const valid = await localInput(active, current.current).catch(() => false);
    if (
      !valid &&
      mounted.current &&
      dirty.current &&
      active === session.current &&
      version === seq.current
    ) {
      setUnsafe(true);
      setStatus("此设备未保存草稿");
      setError("本机草稿已放弃或无法核实，请复制、下载或重新编辑。");
    }
    return valid;
  };
  const save = async (manual: boolean) => {
    if (conflict && !manual) return;
    clearTimeout(timer.current);
    clearTimeout(draftTimer.current);
    if (leaveState.current.composing) return;
    if (!manual && !dirty.current) return;
    if (placeholders(current.current.body).length) {
      setStatus("附件尚未完成，草稿仅在本机");
      return;
    }
    const payload = { ...current.current };
    const activeSession = session.current;
    const version = seq.current;
    setBusy(true);
    setStatus("正在保存");
    const operation = (async () => {
      await run({
        type: "note.content",
        session: activeSession,
        id: note.id,
        libraryEpoch: note.libraryEpoch,
        ...payload,
        manual,
      });
      if (seq.current === version && activeSession === session.current) {
        dirty.current = false;
        lastPins.current = "";
        if (demoMode) await clearDraft(note.id, note.libraryEpoch);
        setUnsafe(false);
        setConflict(false);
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
    })();
    queue.current = operation;
    try {
      await operation;
    } catch (e) {
      const safe = (await durable.current) && (await verifyLocal());
      if (
        mounted.current &&
        seq.current === version &&
        activeSession === session.current
      ) {
        setStatus(safe ? "有本机修改，等待核对" : "此设备未保存草稿");
        setUnsafe(!safe);
        setError((e as Error).message);
        if (!demoMode && safe && !isNetworkError(e)) {
          void ensureServerNote(note.id, true)
            .then((next) => {
              if (
                mounted.current &&
                seq.current === version &&
                activeSession === session.current
              ) {
                replace(next);
                setConflict(true);
              }
            })
            .catch(() => {});
        }
      }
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
          (!demoMode || draft.body !== note.body || draft.title !== note.title)
        ) {
          if (!demoMode || ("recovered" in draft && draft.recovered)) {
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
      if (demoMode && dirty.current)
        void putDraft(
          note.id,
          current.current.title,
          current.current.body,
          note.libraryEpoch,
        ).catch(() => {});
    };
  }, [note.id]);
  // 断网刷新后，后台队列可能先于用户核对完成同步。只收起已收到回执的旧提示。
  useEffect(() => {
    if (
      demoMode ||
      !recoveredDraft?.key ||
      mergeText !== null ||
      dirty.current ||
      recoveredDraft.title !== note.title ||
      recoveredDraft.body !== note.body
    )
      return;
    let active = true;
    const key = recoveredDraft.key;
    void local
      .then((db) => db.get("drafts", key))
      .then((remaining) => {
        if (active && !remaining && !dirty.current) setRecoveredDraft(null);
      })
      .catch(() => {
        // 无法确认本机状态时保留核对入口。
      });
    return () => {
      active = false;
    };
  }, [recoveredDraft, mergeText, note.title, note.body, note.revision]);
  useEffect(() => {
    if (dirty.current) {
      if (
        !demoMode &&
        note.origin?.edit_token !== session.current.origin?.edit_token
      ) {
        const active = session.current;
        const version = seq.current;
        let cancelled = false;
        void editorSyncState(active, current.current, note)
          .catch(() => "conflict")
          .then((result) => {
            if (
              cancelled ||
              active !== session.current ||
              seq.current !== version ||
              !dirty.current
            )
              return;
            if (result === "conflict") setConflict(true);
            if (result !== "confirmed" || busy) return;
            dirty.current = false;
            lastPins.current = "";
            session.current = openEditor(note);
            setConflict(false);
            setUnsafe(false);
            setStatus("已保存到本地服务");
            setError("");
          });
        return () => {
          cancelled = true;
        };
      }
      return;
    }
    if (
      session.current.origin?.edit_token !== note.origin?.edit_token ||
      demoMode
    )
      session.current = openEditor(note);
    if (
      current.current.title !== note.title ||
      current.current.body !== note.body
    ) {
      history.current = new BodyHistory();
      hasRange.current = false;
      richSelection.current = { from: 0, to: 0 };
      setRewriteSelection(null);
      setTitle(note.title);
      setBody(note.body);
      current.current = { title: note.title, body: note.body };
      setRichKey((k) => k + 1);
      setStatus("已接收服务端更新");
    }
  }, [note.revision, note.title, note.body, note.origin?.edit_token, busy]);
  const frame = () => ({
    body: current.current.body,
    ...richSelection.current,
  });
  const step = (redo: boolean) => {
    if (leaveState.current.composing) return;
    const target = history.current.step(frame(), redo);
    if (!target) return;
    richSelection.current = { from: target.from, to: target.to };
    hasRange.current = true;
    setRewriteSelection(null);
    edit({ ...current.current, body: target.body }, true);
    setRichKey((k) => k + 1);
  };
  const edit = (next: { title: string; body: string }, replay = false) => {
    if (replay && next.body === current.current.body) return;
    if (!replay && next.body !== current.current.body)
      history.current.record(frame(), leaveState.current.composing);
    if (!replay && !leaveState.current.composing)
      sprint.edit(current.current.body, next.body);
    current.current = next;
    setTitle(next.title);
    setBody(next.body);
    dirty.current = true;
    holdOriginals(next.body);
    seq.current++;
    setStatus("有未保存更改");
    clearTimeout(draftTimer.current);
    {
      const v = seq.current;
      durable.current = (
        demoMode
          ? putDraft(note.id, next.title, next.body, note.libraryEpoch)
          : persist(session.current, next)
      )
        .then(() => {
          if (mounted.current && dirty.current && v === seq.current) {
            setStatus("有本机修改");
            setUnsafe(false);
          }
          return true;
        })
        .catch(() => {
          if (mounted.current && v === seq.current) {
            setUnsafe(true);
            setStatus("此设备未保存草稿");
            setError("浏览器存储不可用，请复制或下载草稿。");
          }
          return false;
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
  const uploadSlot = async (slot: UploadAnchor, signal: AbortSignal) => {
    const owner = session.current;
    if (
      !demoMode &&
      (slot.library_id !== owner.origin?.library_id ||
        slot.authorization_version !== owner.origin?.authorization_version)
    )
      throw Error("上传来源或授权已变化，请核对原件");
    replaceAnchor(
      current.current.body,
      slot,
      note.id,
      note.libraryEpoch || "demo",
      null,
    );
    const file = new File([slot.blob], slot.name, { type: slot.mime });
    const next = await uploadAsset(
      note.id,
      file,
      {
        slot,
        signal,
        onProgress: (sent) =>
          setUploadProgress(slot.name + " · " + sent + "/" + slot.size),
      },
      note.libraryEpoch,
    );
    if (!mounted.current || signal.aborted || owner !== session.current) return;
    await resolveUploadSlot(
      slot,
      false,
      owner.writer,
      () =>
        mounted.current &&
        !signal.aborted &&
        owner === session.current &&
        placeholders(current.current.body).filter((id) => id === slot.id)
          .length === 1,
      () => {
        const replacement = replaceAnchor(
          current.current.body,
          slot,
          note.id,
          note.libraryEpoch || "demo",
          next.uploadedAssetId,
        );
        replace(next);
        edit({ ...current.current, body: replacement });
        setRichKey((k) => k + 1);
        return durable.current;
      },
    );
  };
  const repair = async (id: string, cancel = false) => {
    const slot: UploadAnchor | undefined = await (
      await local
    ).get("state", "upload:" + id);
    if (!slot) throw Error("本机没有此文件，请重新选择原件");
    if (cancel) {
      const owner = session.current;
      const valid = () =>
        mounted.current &&
        session.current === owner &&
        slot.noteId === note.id &&
        slot.epoch === (note.libraryEpoch || "demo") &&
        placeholders(current.current.body).filter((x) => x === id).length === 1;
      await resolveUploadSlot(slot, true, owner.writer, valid, () => {
        edit({
          ...current.current,
          body: replaceAnchor(
            current.current.body,
            slot,
            note.id,
            note.libraryEpoch || "demo",
            null,
          ),
        });
        setRichKey((k) => k + 1);
        return durable.current;
      });
      return;
    }
    if (slot.resolution) throw Error("该占位正在处理，请核对原件");
    const request = new AbortController();
    uploadController.current = request;
    try {
      await uploadSlot(slot, request.signal);
    } finally {
      setUploadProgress("");
    }
  };
  const files = async (files: File[]) => {
    if (!files.length) return;
    const slots = files.map((f, i) =>
      anchor(
        f,
        note.libraryEpoch || "demo",
        note.id,
        session.current.writer,
        i,
        session.current.origin,
      ),
    );
    insert(slots.map((slot) => marker(slot.id)).join("\n"));
    const request = new AbortController();
    uploadController.current = request;
    const failures: string[] = [];
    try {
      const db = await local;
      const tx = db.transaction("state", "readwrite");
      for (const slot of slots) await tx.store.put(slot, "upload:" + slot.id);
      await tx.done;
      for (const slot of slots) {
        if (!mounted.current || request.signal.aborted) break;
        setUploadProgress(slot.name);
        try {
          await uploadSlot(slot, request.signal);
        } catch (e) {
          failures.push(
            slot.name + " #" + (slot.order + 1) + " " + (e as Error).message,
          );
        }
      }
    } catch (e) {
      failures.push((e as Error).message);
    }
    if (mounted.current) {
      if (failures.length) setError(failures.join(" · "));
      if (uploadController.current === request) setUploadProgress("");
    }
  };
  useEffect(() => {
    const grid = document.querySelector(".writing-grid");
    if (!grid) return;
    const observer = new ResizeObserver((entries) => {
      if (entries[0].contentRect.width === 0) return;
      setWritingWidth(entries[0].contentRect.width);
      const narrow = entries[0].contentRect.width < 720;
      setCompact(narrow);
    });
    observer.observe(grid);
    return () => observer.disconnect();
  }, [mode]);
  const activeMode = compact && mode === "split" ? "source" : mode;
  const changeMode = async (m: typeof mode) => {
    if (m === mode) return;
    if ((await prepareLeave("mode")).some((r) => r.status === "needs-action"))
      return;
    if (m === "rich") setRichKey((k) => k + 1);
    setMode(m);
  };
  const paste = async (text: string) =>
    copyPastedAssets(text, async (id) => {
      const cached = data!.assets.find((a) => a.id === id);
      const asset = cached ?? (demoMode ? undefined : await readAssetInfo(id));
      if (!asset) throw Error("找不到原附件，请确认来源笔记仍可用。");
      if (asset.noteId === note.id) return id;
      let blob = cached?.blob;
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
    320,
    280,
    440,
  );
  const assistantOpen =
    panel === "analysis" || panel === "rewrite" || (writing && panel === "writing");
  const viewport = useAvailableWidth("body");
  const assistantPage =
    assistantOpen &&
    (viewport < 1280 || editorRegion - assistantWidth - 6 < 600);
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
  const leaveState = useRef({ composing, conflict });
  leaveState.current.conflict = conflict;
  const beforeComposition = useRef<string | undefined>(undefined);
  const setComposing = (active: boolean) => {
    if (active && !leaveState.current.composing)
      beforeComposition.current = current.current.body;
    if (!active && beforeComposition.current !== undefined) {
      sprint.edit(beforeComposition.current, current.current.body);
      beforeComposition.current = undefined;
    }
    leaveState.current.composing = active;
    if (!active) history.current.finishComposition();
    if (active) clearTimeout(timer.current);
    updateComposing(active);
  };
  useEffect(
    () =>
      registerLeaveGuard(
        note.id,
        inputGuard(
          () => ({
            ...leaveState.current,
            session: session.current,
            seq: seq.current,
            dirty: dirty.current,
            durable: durable.current,
            verifyLocal,
          }),
          () => saveRef.current(false),
        ),
      ),
    [note.id],
  );
  const blank = note.title === "未命名笔记" && !body && title === note.title;
  const blocker = useBlocker(
    () => dirty.current || blank || leaveState.current.composing,
  );
  const navigation = useRef(blocker);
  navigation.current = blocker;
  useEffect(() => {
    if (blocker.state !== "blocked") return;
    let active = true;
    void checkNavigation(
      () => {
        const live = navigation.current;
        if (
          !active ||
          !mounted.current ||
          live.state !== "blocked" ||
          live !== blocker
        )
          return null;
        return {
          target: live.location.key,
          instance: initial,
          noteId: note.id,
          seq: seq.current,
          composing: leaveState.current.composing,
        };
      },
      blocker,
      async () => {
        if (
          blank &&
          !dirty.current &&
          (await ask({
            title: "离开空白笔记",
            message: "这篇笔记还没有标题和正文，要移入回收站吗？",
            confirm: "移入回收站",
            cancel: "保留笔记",
          }))
        )
          await run({ type: "note.delete", id: note.id });
      },
      (error) => setError((error as Error).message),
    );
    return () => {
      active = false;
    };
  }, [blocker, note.id, initial]);
  const comparison: Partial<Draft> & { title: string; body: string } =
    recoveredDraft || {
      ...current.current,
      key: session.current.key,
      origin: session.current.origin,
      seq: session.current.seq,
    };
  const sameScope =
    demoMode ||
    (comparison.origin &&
      note.origin &&
      comparison.origin.library_id === note.origin.library_id &&
      comparison.origin.library_epoch === note.libraryEpoch);
  async function resolve(choice: "merge" | "remote" | "copy") {
    if (choice === "copy") {
      if (placeholders(comparison.body).length) throw Error("请先处理上传占位");
      const id = uid();
      await run({
        type: "note.create",
        recover: true,
        note: { ...note, id, title: comparison.title, body: comparison.body },
      });
      navigate("/notes/" + resolveCreated(id));
      return;
    }
    if (recoveredDraft && dirty.current) throw Error("请先处理正在编辑的内容");
    if (choice === "merge" && mergeText === null) {
      setMergeText(comparison.body);
      return;
    }
    const merged = choice === "merge" ? mergeText : null;
    if (choice === "merge" && (merged === null || !sameScope)) return;
    const active = session.current,
      version = seq.current;
    if (
      !(await ask({
        title: "处理本机草稿",
        message: "确认处理本机草稿并采用所选内容？",
        confirm: "采用所选内容",
        danger: true,
      }))
    )
      return;
    if (session.current !== active || version !== seq.current)
      throw Error("已有新输入，请重新核对");
    if (comparison.key && (recoveredDraft || !(await cancelledInput(active))))
      await discardDraft(comparison.key, comparison.seq, comparison);
    if (session.current !== active || version !== seq.current)
      throw Error("已有新输入，请重新核对");
    setUnsafe(false);
    setMergeText(null);
    session.current = openEditor(note);
    setConflict(false);
    setRecoveredDraft(null);
    setError("");
    clearTimeout(timer.current);
    if (merged !== null) edit({ title: comparison.title, body: merged });
    else {
      dirty.current = false;
      history.current = new BodyHistory();
      hasRange.current = false;
      richSelection.current = { from: 0, to: 0 };
      setRewriteSelection(null);
      setTitle(note.title);
      setBody(note.body);
      current.current = { title: note.title, body: note.body };
      setStatus("已使用服务版本");
    }
    setRichKey((k) => k + 1);
  }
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
      <NoteTools
        save={() => void save(true)}
        link={() => setPanel("references")}
        disabled={busy || composing}
      />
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
              ref={titleRef}
              className="title-input"
              aria-label="笔记标题"
              maxLength={512}
              title={title}
              placeholder="未命名笔记"
              onFocus={(e) => {
                if (title === "未命名笔记") e.currentTarget.select();
              }}
              onKeyDown={async (e) => {
                // 与常见笔记应用一致：标题里回车直接进入正文。
                if (
                  e.key !== "Enter" ||
                  e.nativeEvent.isComposing ||
                  e.keyCode === 229
                )
                  return;
                const body = e.currentTarget
                  .closest("article")
                  ?.querySelector<HTMLElement>(
                    ".writing-grid .cm-content, .writing-grid .ProseMirror",
                  );
                if (!body) return;
                e.preventDefault();
                if (activeMode === "read") {
                  await changeMode("source");
                  requestAnimationFrame(() => {
                    if (document.activeElement === titleRef.current) body.focus();
                  });
                } else body.focus();
              }}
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
              {note.origin && (
                <PropertiesPanel
                  key={note.id}
                  row={note}
                  save={async (original, patch) => {
                    await run({
                      type: "note.meta",
                      id: note.id,
                      original,
                      patch,
                    });
                  }}
                />
              )}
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
                        original: note,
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
            </div>
          }
        />
        {!demoMode && <SourceWatch note={note} />}
        <div className="editor-toolbar">
          <div
            className="segmented"
            role="tablist"
            aria-label="编辑模式"
            onKeyDown={(e) => {
              if (e.nativeEvent.isComposing || !["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) return;
              const tabs = Array.from(e.currentTarget.querySelectorAll<HTMLButtonElement>('[role="tab"]'));
              const index = tabs.indexOf(e.target as HTMLButtonElement);
              if (index < 0) return;
              e.preventDefault();
              const next = e.key === "Home" ? 0 : e.key === "End" ? tabs.length - 1 :
                (index + (e.key === "ArrowLeft" ? -1 : 1) + tabs.length) % tabs.length;
              tabs[next].focus();
            }}
          >
            {(["rich", "source", "read", "split"] as const).map((m, i) =>
              m === "split" && compact ? null : (
                <button
                  key={m}
                  role="tab"
                  tabIndex={activeMode === m ? 0 : -1}
                  aria-selected={activeMode === m}
                  className={activeMode === m ? "selected" : ""}
                  onClick={() => changeMode(m)}
                >
                  {["富文本", "Markdown", "预览", "分栏"][i]}
                </button>
              ),
            )}
          </div>
          <div className="action-row">
            <button className="secondary ask-note" disabled={busy||composing} onClick={()=>navigate("/assistant?notes="+encodeURIComponent(note.id))} title="以本篇笔记为来源提问"><Icon name="spark"/>AI 问答</button>
            {writing && (
              <button
                className="secondary"
                aria-pressed={panel === "writing"}
                onClick={() => setPanel(panel === "writing" ? "" : "writing")}
              >
                {sprint.sprint?.status === "写作中" ? "冲刺 +" + sprint.sprint.added : "创作"}
              </button>
            )}
            {!demoMode && (
              <button
                className="secondary"
                data-note-panel
                onClick={() => setPanel("rewrite")}
              >
                整理选段
              </button>
            )}
            {writingWidth >= 860 && (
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
              <span className="export-label">导出与更多 </span><Icon name="more" />
            </button>
          </div>
        </div>
        {toolsOpen && toolsButton.current && (
          <AnchoredMenu
            anchor={toolsButton.current}
            label="笔记工具"
            onClose={() => setToolsOpen(false)}
          >
            {writingWidth < 860 && (
              <button
                role="menuitem"
                data-note-panel
                onClick={() => setPanel("attachments")}
              >
                附件 {data!.assets.filter((a) => a.noteId === note.id).length}
              </button>
            )}
            {!demoMode && (
              <button role="menuitem" onClick={() => setPanel("structure")}>
                结构变更
              </button>
            )}
            <button
              role="menuitem"
              disabled={busy || composing}
              onClick={() => void save(true)}
              title="保留一个可恢复的版本"
            >
              创建历史版本
            </button>
            {writingWidth < 860 && (
              <button role="menuitem" onClick={() => setPanel("history")}>
                版本历史
              </button>
            )}
            <button
              role="menuitem"
              disabled={busy || composing || (!demoMode && !capabilities()?.ai)}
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
        {error !== libraryError && <ErrorMessage message={error} />}
        {(expired ||
          (params.has("rev") &&
            params.get("rev") !== String(note.revision))) && (
          <p role="status">原命中位置已变化，请核对当前详情。</p>
        )}
        {placeholders(body).map((id, i) => (
          <div key={id} className="inline-note">
            待上传 {i + 1}
            <button
              disabled={!!uploadProgress}
              onClick={() => void repair(id).catch((e) => setError(e.message))}
            >
              重试原件
            </button>
            <button
              disabled={!!uploadProgress}
              onClick={() =>
                void repair(id, true).catch((e) => setError(e.message))
              }
            >
              取消占位
            </button>
          </div>
        ))}
        {uploadProgress && (
          <p role="status">
            {uploadProgress}{" "}
            <button onClick={() => uploadController.current?.abort()}>
              取消上传
            </button>
          </p>
        )}
        {unsafe && <div role="alert">此设备未保存草稿，请先复制或下载</div>}
        {(unsafe || dirty.current) && (
          <button onClick={() => void copyText(body)}>复制正文</button>
        )}
        {(recoveredDraft || conflict || (unsafe && !demoMode)) && (
          <section className="inline-note draft-comparison" aria-labelledby="compare-drafts">
            <strong id="compare-drafts">请核对本机与服务版本</strong>
            <pre>
              本机 · {comparison.title}{" "}
              {comparison.updatedAt &&
                new Date(comparison.updatedAt).toLocaleString()}
              {"\n"}
              {comparison.body}
            </pre>
            <pre>
              服务 · {note.title} {new Date(note.updatedAt).toLocaleString()} · r{note.revision}
              {"\n"}
              {note.body}
            </pre>
            <button onClick={() => void copyText(comparison.body)}>
              复制草稿
            </button>
            <button
              onClick={() =>
                downloadBlob(
                  new Blob([comparison.body]),
                  safeName(comparison.title) + "-草稿.md",
                )
              }
            >
              下载草稿
            </button>
            <button
              onClick={() =>
                void resolve("copy").catch((e) => setError(e.message))
              }
            >
              另存新笔记
            </button>
            {sameScope && mergeText !== null && (
              <textarea
                rows={12}
                aria-label="核对并编辑合并正文"
                value={mergeText}
                onChange={(e) => setMergeText(e.target.value)}
              />
            )}
            {sameScope && (
              <button
                onClick={() =>
                  void resolve("merge").catch((e) => setError(e.message))
                }
              >
                {mergeText === null ? "核对并手工合并" : "采用合并正文"}
              </button>
            )}
            <button
              onClick={() =>
                void resolve("remote").catch((e) => setError(e.message))
              }
            >
              放弃草稿，使用服务版本
            </button>
            <button
              onClick={() => {
                setRecoveredDraft(null);
                setConflict(false);
              }}
            >
              稍后核对
            </button>
          </section>
        )}
        <div
          className="writing-grid"
          onKeyDownCapture={(e) => {
            if (
              e.nativeEvent.isComposing ||
              leaveState.current.composing ||
              !(e.metaKey || e.ctrlKey) ||
              !(e.target as Element).closest(".cm-content,.ProseMirror") ||
              (e.target as Element).closest("input,textarea")
            )
              return;
            const key = e.key.toLowerCase();
            if (key === "z" || key === "y") {
              e.preventDefault();
              e.stopPropagation();
              step(e.shiftKey || key === "y");
            }
          }}
          onCompositionStart={() => setComposing(true)}
          onCompositionEnd={() => setComposing(false)}
          data-mode={activeMode}
          style={
            {
              gridTemplateColumns:
                mode === "split" && !compact
                  ? `minmax(0,1fr) 6px ${previewWidth}px`
                  : undefined,
              columnGap: mode === "split" && !compact ? 0 : undefined,
              "--reading-size": `${data!.preferences.fontSize}px`,
              "--reading-width": `${data!.preferences.readingWidth}px`,
            } as React.CSSProperties
          }
        >
          {mode === "rich" ? (
            <Suspense fallback={<p>正在加载富文本编辑器…</p>}>
              <RichEditor
                onCommand={setCommand}
                key={richKey}
                initial={body}
                history={{
                  step,
                  canUndo: history.current.canUndo,
                  canRedo: history.current.canRedo,
                }}
                initialRange={
                  hasRange.current ? richSelection.current : undefined
                }
                onReady={(fn) => {
                  richInsert.current = fn;
                }}
                onFiles={(f) => void files(f)}
                onPaste={paste}
                onError={setError}
                onSelection={(from, to) => {
                  if (!selectionLocked.current) {
                    hasRange.current = true;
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
                key={richKey + ":" + request}
                initialRange={
                  fresh
                    ? (hit ?? undefined)
                    : hasRange.current
                      ? richSelection.current
                      : undefined
                }
                onDraftDrop={(id, pos) => draftDrop.current?.(id, pos)}
                onRange={(from, to) => {
                  if (!selectionLocked.current) {
                    hasRange.current = true;
                    richSelection.current = { from, to };
                  }
                }}
                onCommand={setCommand}
                onSelectionChange={setRewriteSelection}
                value={body}
                onHistory={step}
                onChange={(body, replay, steps) => {
                  if (replay)
                    history.current.follow(
                      frame(),
                      body,
                      replay === "redo",
                      steps,
                    );
                  edit({ ...current.current, body }, !!replay);
                }}
                onComposition={setComposing}
                onSave={() => void save(true)}
                highlight={
                  params.has("column")
                    ? undefined
                    : params.get("highlight") || undefined
                }
                line={Number(params.get("line"))}
                onFiles={(f) => void files(f)}
                onPaste={paste}
                onReady={(fn) => {
                  sourceInsert.current = fn;
                }}
                onError={setError}
              />
              {mode === "split" && !compact && (
                <ResizeHandle
                  label="调整编辑与预览宽度"
                  value={previewWidth}
                  onChange={setPreviewWidth}
                  min={240}
                  max={Math.max(240, writingWidth - 280)}
                  reverse
                  reset={320}
                />
              )}
              <div className="reading-block">
                <MarkdownView body={body} />
              </div>
            </>
          )}
        </div>
        {!demoMode && (
          <EditorActions
            note={note}
            body={body}
            saveBody={async (original, next) => {
              if (
                conflict ||
                busy ||
                leaveState.current.composing ||
                current.current.body !== original
              )
                throw Error("正文已变化，请核对原文。");
              edit({ ...current.current, body: next });
              setRichKey((k) => k + 1);
              await saveRef.current(false);
              if (dirty.current || current.current.body !== next)
                throw Error("正文尚未确认，已保留草稿。");
            }}
          />
        )}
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
            {(error || unsafe || dirty.current) && (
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
        {command && (
          <WritingMenu
            note={note}
            command={command}
            onClose={() => setCommand(undefined)}
          />
        )}
        {panel === "attachments" && (
          <Attachments
            note={{ ...note, body }}
            onFiles={files}
            onClose={() => setPanel("")}
            onInsert={insert}
          />
        )}{" "}
        {panel === "structure" && (
          <StructureHistory note={note} onClose={() => setPanel("")} />
        )}
        {panel === "history" && (
          <History
            note={note}
            onClose={() => setPanel("")}
            onRestore={async (id, v) => {
              clearTimeout(timer.current);
              clearTimeout(draftTimer.current);
              if (dirty.current || composing) throw Error("请先处理本机修改");
              await queue.current;
              const token = demoMode
                ? undefined
                : await previewRestore(note, id);
              if (token?.missing.length)
                throw Error("缺少附件 " + token.missing.join("、"));
              if (dirty.current) throw Error("请先处理本机修改");

              await run({
                type: "history.restore",
                original: note,
                token: token?.preview_token,
                id: note.id,
                versionId: id,
              });
              if (dirty.current || !mounted.current || !demoMode) return;
              seq.current++;
              dirty.current = false;
              setTitle(v.title);
              setBody(v.body);
              current.current = { title: v.title, body: v.body };
              if (demoMode) await clearDraft(note.id, note.libraryEpoch);
              setUnsafe(false);
              setConflict(false);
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
          min={280}
          max={440}
          reverse
          reset={320}
        />
      )}
      {writing && panel === "writing" && (
        <WritingPanel id={note.id} body={body} frame={frame} drop={draftDrop}
          sprint={sprint} close={() => setPanel("")} />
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

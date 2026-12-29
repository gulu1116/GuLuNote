import { isEnter } from "../lib/keyboard";
import { useLatest } from "../hooks/latest";
import { discard } from "../lib/confirm";
import { useQuestionRuns } from "../hooks/question-runs";
import { TaskSourcesPicker } from "../components/TaskSourcesPicker";
import { pageNumbers } from "../lib/scope-preview";
import {
  ResizeHandle,
  usePanelWidth,
  useAvailableWidth,
} from "../components/ResizeHandle";
import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import {
  MaterialPicker,
  SelectedMaterials,
} from "../components/MaterialPicker";
import { initialMaterials, type Choice } from "../lib/question-materials";
import { ProviderChoice } from "../components/ProviderChoice";
import { readDenied } from "../lib/network-errors";
import { api, write, capabilities, recoveryScope } from "../data/session";
import { useLibrary } from "../data/context";
import { type QuestionOptions, sectionNames, uid } from "../data/types";
import { askLibrary, demoMode } from "../data/repository";
import { folderById, folderPath, notesInScope } from "../lib/domain";
import { idSet } from "../lib/group-by";
import { aiErrorMessage } from "../lib/ai-errors";
import { ScopePicker } from "../components/ScopePicker";
import { type Provider, providerReady } from "../lib/providers";
import { Icon, Modal, ErrorMessage } from "../components/Primitives";
import { PdfSources } from "../components/PdfSources";
import { Conversations, type Conversation } from "../components/Conversations";
import {
  conversationPurposes,
  sameConversationProvider,
} from "../lib/conversations";
import {
  ConversationMessages,
  entry,
  type Entry,
} from "../components/ConversationMessages";

const workflowPrompts = {
  general: "",
  compare:
    "请对比这些资料的结论、原句、记录时间和适用条件。列出相同点与可能冲突，区分事实和推测，不自行决定哪篇正确，每项保留来源。",
  decisions:
    "请梳理这些资料中的决策变化：时间、选择、原因、依据和未解决问题。区分事件日期与笔记修改时间，没有依据的因果留作待确认，每项保留来源。",
  weekly:
    "请回顾本周资料中的新知识、反复出现的问题、未解决问题、未完成行动与值得重读的资料。只概括实际读取的资料和待办，保留来源，说明覆盖不足之处。",
};
type SavedView = {
  title?: string;
  question?: string;
  mode?: "basic" | "agent";
  collectionId?: string;
  workflow?: QuestionOptions["workflow"];
  pdfIds?: string[];
  taskIds?: string[];
  projectIds?: string[];
  pageInputs?: Record<string, string>;
  includeTasks?: boolean;
  globalSession?: boolean;
  includeGlobal?: boolean;
  id: string;
  scope: string;
  selected: string[];
  archived: boolean;
  providerId?: string;
  providerRevision?: string;
};
function savedView(): SavedView | null {
  const params = new URLSearchParams(location.search);
  const workflow = params.get("workflow") as QuestionOptions["workflow"];
  if (
    params.has("account") ||
    params.has("notes") ||
    params.has("task") ||
    params.has("project") ||
    params.has("q") ||
    params.has("collection") ||
    (workflow && workflow in workflowPrompts)
  )
    return {
      id: "",
      providerId: params.get("account") || undefined,
      ...initialMaterials(params),
      archived: false,
      workflow: workflow && workflow in workflowPrompts ? workflow : "general",
    };
  try {
    return JSON.parse(
      sessionStorage.getItem("gulunote.assistant.view") || "null",
    );
  } catch {
    return null;
  }
}
export function Assistant() {
  const available = useAvailableWidth(".workspace");
  const historyMax = Math.max(200, Math.min(480, available - 430));
  const [historyWidth, setHistoryWidth] = usePanelWidth(
    "assistant.history",
    250,
    200,
    historyMax,
  );
  const { data } = useLibrary();
  const navigate = useNavigate();
  const [initial] = useState(() => {
    const view = savedView();
    const account = new URLSearchParams(location.search).get("account");
    if (account) {
      localStorage.setItem("gulunote.provider", account);
    }
    return view;
  });
  useEffect(() => {
    const params = new URLSearchParams(location.search);
    if (
      params.has("account") ||
      params.has("notes") ||
      params.has("task") ||
      params.has("project") ||
      params.has("q") ||
      params.has("workflow") ||
      params.has("collection")
    )
      navigate("/assistant", { replace: true });
  }, [navigate]);
  const [sessionId, setSessionId] = useState(initial?.id || "");
  const { begin, leave, busy, pending, generating } =
    useQuestionRuns(sessionId);
  const selection = useRef(0);
  // 会话绑定的范围与输入框当前选择分开，切换范围后首次发送才另开对话。
  const [globalSession, setGlobalSession] = useState(!!initial?.globalSession);
  const globalKey = "gulunote.assistant.global." + recoveryScope();
  const reviewKey = "gulunote.assistant.review." + recoveryScope();
  const [reviewBeforeSend, setReviewBeforeSend] = useState(
    () => localStorage.getItem(reviewKey) === "true",
  );
  const globalDefault = () => localStorage.getItem(globalKey) === "true";
  const [includeGlobal, setIncludeGlobal] = useState(() => {
    if (initial?.includeGlobal !== undefined) return initial.includeGlobal;
    if (initial?.id) return !!initial.globalSession;
    if (initial && initial.scope !== "all") return false;
    return globalDefault();
  });
  function chooseGlobal(enabled: boolean) {
    setIncludeGlobal(enabled);
    localStorage.setItem(globalKey, String(enabled));
  }
  const [requestMode, setRequestMode] = useState<"basic" | "agent">(
    initial?.mode || "basic",
  );
  const [workflow, setWorkflow] = useState<QuestionOptions["workflow"]>(
    initial?.workflow || "general",
  );
  const [taskIds, setTaskIds] = useState<string[]>(initial?.taskIds || []);
  const [projectIds, setProjectIds] = useState<string[]>(
    initial?.projectIds || [],
  );
  const [materialOpen, setMaterialOpen] = useState(false);
  const [collectionId, setCollectionId] = useState(initial?.collectionId);
  const [pageInputs, setPageInputs] = useState<Record<string, string>>(
    initial?.pageInputs || {},
  );
  const [pdfIds, setPdfIds] = useState<string[]>(initial?.pdfIds || []);
  const [includeTasks, setIncludeTasks] = useState(
    initial?.includeTasks || false,
  );
  const [question, setQuestion] = useState(
      initial?.question ??
        (initial?.workflow ? workflowPrompts[initial.workflow] : ""),
    ),
    [scope, setScope] = useState(initial?.scope || "all"),
    [selected, setSelected] = useState<string[]>(initial?.selected || []),
    [scopeOpen, setScopeOpen] = useState(false);
  const [reselecting, setReselecting] = useState(false);
  const [draftScope, setDraftScope] = useState("all");
  const [draftSelected, setDraftSelected] = useState<string[]>([]);
  const [provider, setProvider] = useState<Provider>(),
    [entries, setEntries] = useState<Entry[]>([]),
    [error, setError] = useState(""),
    [elapsed, setElapsed] = useState(0),
    [citation, setCitation] = useState<{ request: string; id: string }>();
  const evidence = entries
    .find((e) => e.id === citation?.request)
    ?.answer?.evidence.find((e) => e.id === citation?.id);
  const historyGeneration = useRef(0);
  const pageGeneration = useRef(0);
  const access = recoveryScope();
  function invalidateHistoryReads() {
    // A denial on either route supersedes both outstanding reads.
    historyGeneration.current++;
    pageGeneration.current++;
    setLoadingOlder(false);
  }
  function hideHistory() {
    invalidateHistoryReads();
    setEntries((rows) =>
      rows.filter((e) => e.id.startsWith("draft-") && !e.answer),
    );
    setCitation(undefined);
    setSessionTitle("");
    setOlder(null);
    cursorInitialized.current = false;
  }
  const initialProviderResolved = useRef(false);
  const [binding, setBinding] = useState({
    providerId: initial?.providerId,
    providerRevision: initial?.providerRevision,
  });
  const [sessionTitle, setSessionTitle] = useState(initial?.title || "");
  const [historyOpen, setHistoryOpen] = useState(
    () => window.matchMedia("(min-width: 1100px)").matches,
  );
  useEffect(() => {
    const wide = window.matchMedia("(min-width: 1100px)");
    const resize = () => setHistoryOpen(wide.matches);
    wide.addEventListener("change", resize);
    return () => wide.removeEventListener("change", resize);
  }, []);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [historyLoading, setHistoryLoading] = useState(!!initial?.id);
  const cursorInitialized = useRef(false);
  const [older, setOlder] = useState<string | null>(null);
  const [loadingOlder, setLoadingOlder] = useState(false);
  const [notice, setNotice] = useState("");
  const [unconfirmed, setUnconfirmed] = useState<string[]>([]);
  const scroll = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  const followBottom = useRef(true);
  const activeSession = useLatest(sessionId);
  const notesKey = useMemo(
    () => (sessionId ? data!.notes.map((n) => n.id).join(",") : ""),
    [data!.notes, sessionId],
  );
  const waiting = entries.some((e) =>
    ["queued", "generating"].includes(e.status),
  );
  useEffect(() => {
    if (demoMode || busy || !sessionId) return;
    let active = true;
    const load = () => {
      const generation = ++historyGeneration.current;
      const current = () =>
        active &&
        generation === historyGeneration.current &&
        activeSession.current === sessionId &&
        access === recoveryScope();
      return api("/ai/history?session_id=" + encodeURIComponent(sessionId))
        .then((r) => {
          if (current()) {
            if (
              !Array.isArray(r.items) ||
              r.items.some((item: any) => item.session_id !== sessionId)
            ) {
              setHistoryLoading(false);
              return;
            }
            if (!r.items.length) {
              // Only a complete first query is authoritative for this session.
              if (r.next_before === null) hideHistory();
              setHistoryLoading(false);
              return;
            }
            setEntries((old) =>
              [
                ...old.filter(
                  (e) =>
                    !r.items.some(
                      (n: any) => n.id === e.id || n.id === e.serverId,
                    ),
                ),
                ...r.items.map(entry),
              ].sort((a, b) => a.createdAt.localeCompare(b.createdAt)),
            );
            if (!cursorInitialized.current) {
              setOlder(r.next_before || null);
              cursorInitialized.current = true;
            }
            const last = r.items.at(-1);
            if (last)
              setBinding({
                providerId: last.provider_id,
                providerRevision: String(last.provider_revision),
              });
            setHistoryLoading(false);
          }
        })
        .catch((e) => {
          if (current()) {
            if (readDenied(e)) hideHistory();
            setError(e.message);
            setHistoryLoading(false);
          }
        });
    };
    void load();
    // 本页发起的请求已有进度轮询，切回后先读取一次，结束时再取最终结果。
    const timer = waiting && !pending ? setInterval(load, 1500) : undefined;
    window.addEventListener("focus", load);
    return () => {
      active = false;
      clearInterval(timer);
      window.removeEventListener("focus", load);
    };
  }, [access, busy, notesKey, waiting, sessionId, pending]);
  useEffect(() => {
    const box = scroll.current;
    if (!followBottom.current || !box) return;
    // Keep the beginning of a long answer visible, even on a phone.
    const answer = box.querySelector(
      ".conversation-entry:last-child .answer-body",
    );
    box.scrollTop = answer
      ? Math.min(
          box.scrollHeight - box.clientHeight,
          box.scrollTop +
            answer.getBoundingClientRect().top -
            box.getBoundingClientRect().top -
            8,
        )
      : box.scrollHeight;
  }, [entries, historyLoading]);
  useEffect(() => {
    if (!busy) return;
    setElapsed(0);
    const timer = setInterval(() => setElapsed((v) => v + 1), 1000);
    return () => clearInterval(timer);
  }, [busy]);
  const [includeArchived, setIncludeArchived] = useState(
    initial?.archived || false,
  );
  useEffect(() => {
    sessionStorage.setItem(
      "gulunote.assistant.view",
      JSON.stringify({
        id: sessionId,
        globalSession,
        includeGlobal,
        title: sessionTitle,
        scope,
        selected,
        archived: includeArchived,
        providerId: provider?.id,
        providerRevision: provider?.revision,
        workflow,
        question,
        mode: requestMode,
        pdfIds,
        taskIds,
        projectIds,
        collectionId,
        pageInputs,
        includeTasks,
      }),
    );
  }, [
    sessionId,
    globalSession,
    includeGlobal,
    sessionTitle,
    scope,
    selected.join(","),
    includeArchived,
    provider?.id,
    provider?.revision,
    workflow,
    question,
    requestMode,
    pdfIds.join(","),
    taskIds,
    projectIds,
    collectionId,
    pageInputs,
    includeTasks,
  ]);
  useEffect(() => {
    if (!initial?.collectionId || initial.id || initial.selected?.length)
      return;
    const attempt = selection.current;
    let active = true;
    api("/ai/collections")
      .then((r) => {
        const c = r.items.find((c: any) => c.id === initial.collectionId);
        if (!c) throw Error("合集已删除");
        return write("/ai/collections/preview", { filters: c.filters_json });
      })
      .then((r) => {
        if (active && attempt === selection.current) {
          setSelected(r.note_ids);
          setScope("selected");
        }
      })
      .catch((e) => {
        if (active && attempt === selection.current) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [initial?.collectionId]);
  const newTopic = () => {
    selection.current++;
    leave();
    invalidateHistoryReads();
    setCitation(undefined);
    setSessionId("");
    setGlobalSession(false);
    setSessionTitle("");
    setBinding({ providerId: undefined, providerRevision: undefined });
    setEntries([]);
    setOlder(null);
    cursorInitialized.current = false;
    setHistoryLoading(false);
    setError("");
    followBottom.current = true;
  };
  function chooseWorkflow(key: keyof typeof workflowPrompts) {
    newTopic();
    setWorkflow(key);
    setQuestion((text) =>
      Object.values(workflowPrompts).includes(text)
        ? workflowPrompts[key]
        : text,
    );
  }
  const startNew = async () => {
    if (
      question.trim() &&
      !(await discard("放弃未发送的问题并新建对话？", "新建对话"))
    )
      return;
    setSettingsOpen(false);
    newTopic();
    if (scope === "all" && !pdfIds.length && !includeTasks)
      setIncludeGlobal(globalDefault());
    setQuestion("");
    setNotice("");
    if (window.innerWidth < 1100) setHistoryOpen(false);
    setTimeout(() => input.current?.focus(), 0);
  };
  const selectConversation = async (c: Conversation) => {
    const attempt = ++selection.current;
    if (c.id === sessionId) {
      if (window.innerWidth < 1100) setHistoryOpen(false);
      return;
    }
    try {
      const [sections, configured] = await Promise.all([
        api("/sections"),
        api("/providers"),
      ]);
      if (attempt !== selection.current || access !== recoveryScope()) return;
      leave();
      setHistoryLoading(true);
      const nextScope =
        c.scope.kind === "selected_objects"
          ? "objects"
          : c.scope.kind === "selected_notes"
            ? "selected"
            : c.scope.kind === "folder"
              ? c.scope.folder_id!
              : c.scope.kind === "section"
                ? sections.items.find((s: any) => s.id === c.scope.section_id)
                    ?.code || "selected"
                : c.scope.kind === "all"
                  ? "all"
                  : "selected";
      const p = configured.items.find((p: Provider) => p.id === c.provider_id);
      if (p) localStorage.setItem("gulunote.provider", p.id);
      invalidateHistoryReads();
      setCitation(undefined);
      setProvider(p);
      setBinding({
        providerId: c.provider_id,
        providerRevision: c.provider_revision,
      });
      setEntries([]);
      setOlder(null);
      cursorInitialized.current = false;
      setNotice(
        question.trim() ? "已保留输入，请核对当前对话的服务和资料。" : "",
      );
      setIncludeGlobal(!!c.scope.include_global);
      setGlobalSession(!!c.scope.include_global);
      setScope(nextScope);
      setSelected(c.scope.note_ids || []);
      setIncludeArchived(!!c.scope.include_archived);
      setSessionId(c.id);
      setSessionTitle(c.title);
      setWorkflow(c.workflow || "general");
      setRequestMode(c.mode || "basic");
      setPdfIds(c.scope.pdf_asset_ids || []);
      setTaskIds(c.scope.task_ids || []);
      setProjectIds(c.scope.project_ids || []);
      setCollectionId(c.scope.collection_id);
      setPageInputs(
        Object.fromEntries(
          Object.entries(c.scope.pdf_pages || {}).map(([id, pages]) => [
            id,
            pages.join(","),
          ]),
        ),
      );
      setIncludeTasks(!!c.scope.include_tasks);
      setError("");
      followBottom.current = true;
      if (window.innerWidth < 1100) setHistoryOpen(false);
    } catch (e) {
      if (attempt !== selection.current || access !== recoveryScope()) return;
      setError((e as Error).message);
    }
  };
  const chooseProvider = (p: Provider | undefined) => {
    if (!initialProviderResolved.current) {
      initialProviderResolved.current = true;
      if (initial?.id && !sameConversationProvider(initial, p)) {
        newTopic();
        setNotice("已切换账号，接下来的问题会开始新对话。旧对话仍在左侧保留。");
      }
    } else if (
      provider &&
      p &&
      (p.id !== provider.id || p?.revision !== provider.revision)
    ) {
      newTopic();
      setNotice("账号或模型已切换，已开始新对话。");
    }
    setProvider(p);
  };
  const loadOlder = async () => {
    if (!older || loadingOlder) return;
    const sid = sessionId;
    const generation = pageGeneration.current;
    const current = () =>
      activeSession.current === sid &&
      generation === pageGeneration.current &&
      access === recoveryScope();
    const height = scroll.current?.scrollHeight || 0;
    setLoadingOlder(true);
    try {
      const r = await api(
        `/ai/history?session_id=${encodeURIComponent(sid)}&before_id=${encodeURIComponent(older)}`,
      );
      if (
        !current() ||
        !Array.isArray(r.items) ||
        r.items.some((item: any) => item.session_id !== sid)
      )
        return;
      followBottom.current = false;
      setEntries((old) => [
        ...r.items
          .map(entry)
          .filter((e: Entry) => !old.some((n) => n.id === e.id)),
        ...old,
      ]);
      setOlder(r.next_before || null);
      requestAnimationFrame(() => {
        if (scroll.current)
          scroll.current.scrollTop += scroll.current.scrollHeight - height;
      });
    } catch (e) {
      if (current()) {
        if (readDenied(e)) hideHistory();
        setError((e as Error).message);
      }
    } finally {
      if (generation === pageGeneration.current) setLoadingOlder(false);
    }
  };
  const folder = folderById(data!.folders, scope);
  const exact = scope === "objects";
  const manual = exact || scope === "selected";
  const noteScope = manual ? selected : scope;
  const materials: Choice[] = [
    ...(manual ? selected : []).map((id) => ({ kind: "note" as const, id })),
    ...(includeTasks ? taskIds : []).map((id) => ({
      kind: "task" as const,
      id,
    })),
    ...projectIds.map((id) => ({ kind: "project" as const, id })),
  ];
  const empty =
    !includeGlobal &&
    (exact ? !materials.length : scope === "selected" && !selected.length);
  const enabled = demoMode || !!capabilities()?.ai;
  const showSetup = !enabled && !entries.length && !historyLoading;
  const scopeName = includeGlobal
    ? "全局依据"
    : exact
      ? [
          selected.length ? selected.length + " 篇笔记" : "",
          taskIds.length ? taskIds.length + " 项任务" : "",
          projectIds.length ? projectIds.length + " 个项目" : "",
        ]
          .filter(Boolean)
          .join(" · ") || "请选择资料"
      : scope === "selected"
        ? `已选 ${selected.length} 篇笔记`
        : scope === "all"
          ? "全部笔记"
          : (sectionNames as Record<string, string>)[scope] ||
            data!.notes.find((n) => n.id === scope)?.title ||
            (folder
              ? folderPath(data!.folders, folder.id, folder.section)
              : "请选择范围");
  const sessionReadOnly =
    !!sessionId &&
    !!binding.providerId &&
    !sameConversationProvider(binding, provider);
  const locked = !!pending || waiting || historyLoading;
  const ready =
    (demoMode ||
      (capabilities()?.ai &&
        providerReady(provider, requestMode === "agent"))) &&
    !sessionReadOnly &&
    !historyLoading;
  const changesSession = !!sessionId && includeGlobal !== globalSession;
  const submit = async (retry?: string) => {
    const text = retry || question.trim();
    if (!text || locked || !ready || empty) return;
    const id = "draft-" + uid();
    const previous = changesSession ? undefined : sessionId || undefined;
    const run = begin(id, previous);
    followBottom.current = true;
    setNotice("");
    setError("");
    if (!retry || question.trim() === text) setQuestion("");
    const current: Entry = {
      id,
      question: text,
      status: "generating",
      provider: provider
        ? `${provider.display_name} · ${provider.model}`
        : "演示服务",
      scope: scopeName,
      global: includeGlobal,
      createdAt: new Date().toISOString(),
    };
    // 本地离线失败没有服务端轮次。重发时替换提示，保留已入库的历史。
    setEntries((items) => [
      ...items.filter(
        (e) =>
          !(
            e.id.startsWith("draft-") &&
            !e.serverId &&
            e.status === "failed" &&
            e.question === text
          ),
      ),
      current,
    ]);
    // 回执可能晚于用户切换对话，后台请求只更新自己的运行状态。
    let attached = false;
    const attachSession = (sid?: string) => {
      if (!sid || attached) return;
      attached = true;
      run.bind(sid);
      if (!run.visible()) return;
      if (sid !== sessionId) {
        invalidateHistoryReads();
        setCitation(undefined);
        setOlder(null);
        cursorInitialized.current = false;
        setEntries((items) => items.filter((e) => e.id === id));
        setSessionTitle(text.slice(0, 128));
      }
      setGlobalSession(includeGlobal);
      setSessionId(sid);
    };
    try {
      const answer = await askLibrary(
        text,
        includeGlobal ? "all" : noteScope,
        data!,
        run.signal,
        (r) => {
          attachSession(r.session_id);
          if (!run.visible()) return;
          setBinding({
            providerId: provider?.id,
            providerRevision: provider?.revision,
          });
          setEntries((items) =>
            items.map((e) =>
              e.id === id
                ? {
                    ...e,
                    phase: r.phase,
                    serverId: r.id,
                    status:
                      r.state === "needs_confirmation" ? r.state : e.status,
                  }
                : e,
            ),
          );
        },
        !includeGlobal && includeArchived,
        previous,
        {
          workflow,
          reviewBeforeSend,
          ...(includeGlobal
            ? { includeGlobal: true }
            : {
                pdfIds,
                taskIds,
                projectIds,
                exactMaterials: exact,
                collectionId,
                pdfPages: Object.fromEntries(
                  pdfIds.map((id) => [id, pageNumbers(pageInputs[id] || "")]),
                ),
                includeTasks,
              }),
          mode: requestMode,
          providerId: provider?.id,
          providerRevision: provider?.revision,
        },
      );
      attachSession(answer.sessionId);
      if (!run.visible()) return;
      setSessionTitle((old) => old || text.slice(0, 128));
      setEntries((items) =>
        items.map((e) =>
          e.id === id
            ? { ...e, id: answer.requestId || id, answer, status: "completed" }
            : e,
        ),
      );
    } catch (e) {
      if (!run.visible()) {
        if (!attached && access === recoveryScope() && !run.signal.aborted)
          setUnconfirmed((old) => [...old, text]);
        return;
      }
      setQuestion((current) => current || text);
      if ((e as Error).name === "PreviewCancelled") {
        setEntries((items) => items.filter((item) => item.id !== id));
        input.current?.focus();
        return;
      }
      setEntries((items) =>
        items.map((item) =>
          item.id === id
            ? {
                ...item,
                error:
                  (e as Error).name === "AbortError"
                    ? "已停止，本次未得到完整回答。"
                    : aiErrorMessage((e as Error).message),
                status: run.signal.aborted
                  ? "cancelled"
                  : item.status === "needs_confirmation"
                    ? item.status
                    : "failed",
              }
            : item,
        ),
      );
    } finally {
      run.finish();
    }
  };
  const previewScope =
    !settingsOpen || includeGlobal || exact ? null : noteScope;
  const sources = useMemo(() => {
    if (previewScope === null) return;
    const notes = notesInScope(
      data!.notes,
      data!.folders,
      previewScope,
      includeArchived,
    );
    const ids = idSet(notes);
    const assets = demoMode || !ids.size ? [] : data!.assets.filter((a) => ids.has(a.noteId));
    return { notes, ids, assets };
  }, [previewScope, includeArchived, data!.notes, data!.folders, data!.assets]);
  return (
    <section
      className={`content-panel assistant-page ${historyOpen && !demoMode ? "history-open" : "history-hidden"}`}
      style={{ "--history-width": `${historyWidth}px` } as React.CSSProperties}
    >
      {!demoMode && historyOpen && (
        <aside className="assistant-history" aria-label="对话导航">
          <div className="conversation-heading">
            <strong>对话</strong>
            <button
              className="icon-btn"
              aria-label="收起对话列表"
              onClick={() => setHistoryOpen(false)}
            >
              <Icon name="chevron-left" />
            </button>
          </div>
          <Conversations
            current={sessionId}
            generating={generating}
            version={
              entries.map((e) => e.status).join(",") + generating.join(",")
            }
            onSelect={(c) => void selectConversation(c)}
            onNew={enabled ? startNew : undefined}
            onRename={(id, title) => {
              if (id === sessionId) setSessionTitle(title);
            }}
          />
        </aside>
      )}
      {!demoMode && historyOpen && (
        <ResizeHandle
          label="调整对话列表宽度"
          value={historyWidth}
          onChange={setHistoryWidth}
          min={200}
          max={historyMax}
          reset={250}
        />
      )}
      <div className="assistant-main">
        <header className="assistant-head">
          <div className="assistant-heading">
            {!demoMode && !historyOpen && (
              <button
                className="icon-btn"
                aria-label="展开对话列表"
                title="展开对话列表"
                onClick={() => setHistoryOpen(true)}
              >
                <Icon name="history" />
              </button>
            )}
            <h1 title={sessionTitle}>{sessionTitle || "AI 问答"}</h1>
            {!demoMode && !historyOpen && enabled && (
              <button
                className="icon-btn"
                aria-label="新对话"
                title="新对话"
                onClick={startNew}
              >
                <Icon name="plus" />
              </button>
            )}
          </div>
          {!demoMode && enabled && (
            <ProviderChoice
              onSelect={chooseProvider}
              needsAgent={requestMode === "agent"}
              selectedId={provider?.id}
              disabled={locked}
            />
          )}
        </header>
        {enabled && (
          <div className="assistant-context">
            <p className="assistant-scope">
              {changesSession && "下一问 · "}
              {scopeName} · {requestMode === "agent" ? "增强检索" : "基础问答"}
              {workflow &&
                workflow !== "general" &&
                " · " + conversationPurposes[workflow]}
              {!demoMode &&
                !includeGlobal &&
                manual &&
                !!materials.length &&
                materials.length <= 8 && (
                  <>
                    （
                    <SelectedMaterials
                      choices={materials}
                      includeArchived={includeArchived}
                    />
                    ）
                  </>
                )}
            </p>
            {!demoMode && (
              <button
                className="text-button"
                disabled={locked}
                onClick={() => setMaterialOpen(true)}
              >
                选择资料
              </button>
            )}
            <button
              className="icon-btn"
              aria-label="问答设置"
              title="问答设置"
              disabled={locked}
              onClick={() => setSettingsOpen(true)}
            >
              <Icon name="sliders" />
            </button>
          </div>
        )}
        {!enabled ? (
          <div
            className={
              showSetup ? "assistant-welcome ai-welcome-off" : "assistant-tip"
            }
            role="status"
          >
            {showSetup ? (
              <>
                <Icon name="spark" />
                <h2>AI 问答已关闭</h2>
                <p>
                  历史对话仍可查看。开启后，登录 Codex 或添加 API
                  服务，即可用笔记、任务和项目提问。
                </p>
              </>
            ) : (
              <span>AI 问答已关闭，历史对话仍可查看。</span>
            )}
            <button
              className={showSetup ? "primary" : "text-button"}
              onClick={() => navigate("/settings/ai?returnTo=/assistant")}
            >
              前往 AI 服务
            </button>
          </div>
        ) : !demoMode && !providerReady(provider, requestMode === "agent") ? (
          <div className="assistant-tip" role="status">
            <span>
              {provider ? "当前模型尚未通过连接测试。" : "连接模型后即可提问。"}
            </span>
          </div>
        ) : null}
        {notice && (
          <p className="inline-note" role="status">
            {notice}
          </p>
        )}
        {unconfirmed.length > 0 && (
          <div className="assistant-tip" role="status">
            <span>后台问题未收到回执。请先检查历史对话，避免重复发送。</span>
            <button
              className="text-button"
              disabled={!!question || locked}
              onClick={() => {
                setQuestion(unconfirmed[0]);
                setUnconfirmed((old) => old.slice(1));
                input.current?.focus();
              }}
            >
              找回原问题
            </button>
            <button
              className="icon-btn"
              aria-label="忽略未确认的问题"
              onClick={() => setUnconfirmed((old) => old.slice(1))}
            >
              <Icon name="close" />
            </button>
          </div>
        )}
        {enabled && sessionReadOnly && (
          <p className="ai-input-hint" role="status">
            这段对话的账号配置已变化，可以继续阅读。
            <button className="text-button" onClick={startNew}>
              用当前账号新建对话
            </button>
          </p>
        )}
        {settingsOpen && (
          <Modal title="资料与问答设置" onClose={() => setSettingsOpen(false)}>
            <p className="inline-note">
              调整资料范围、用途或回答方式后会开始新对话，原对话保留。
            </p>
            <div className="assistant-options">
              <label>
                回答方式{" "}
                <select
                  className="secondary"
                  aria-label="回答方式"
                  value={requestMode}
                  disabled={locked}
                  onChange={(e) => {
                    newTopic();
                    setRequestMode(e.target.value as "basic" | "agent");
                  }}
                >
                  <option value="basic">基础问答</option>
                  <option value="agent">增强检索</option>
                </select>
              </label>
              <label>
                用途{" "}
                <select
                  className="secondary"
                  aria-label="资料使用方式"
                  value={workflow}
                  disabled={locked}
                  onChange={(e) => {
                    const key = e.target.value as keyof typeof workflowPrompts;
                    chooseWorkflow(key);
                  }}
                >
                  <option value="general">自由提问</option>
                  <option value="compare">比较资料</option>
                  <option value="decisions">梳理决策</option>
                  <option value="weekly">回顾本周</option>
                </select>
              </label>
            </div>
            <div className="scope-bar">
              <span className="tag">范围：{scopeName}</span>
              <button
                className="text-button"
                disabled={locked}
                onClick={() => {
                  setReselecting(false);
                  setDraftScope(exact ? "selected" : scope);
                  setDraftSelected(selected);
                  setSettingsOpen(false);
                  setScopeOpen(true);
                }}
              >
                调整范围
              </button>
              <button
                className="text-button"
                disabled={locked}
                onClick={startNew}
              >
                新话题
              </button>
            </div>
            {includeGlobal ? (
              <p className="inline-note">
                每次提问都会检索笔记、任务、计划和项目等资料。调整范围或改选资料会关闭全局依据。
              </p>
            ) : exact ? (
              <p className="inline-note">
                仅使用逐项勾选的资料。调整为笔记范围后可另选附件或待办。
              </p>
            ) : sources && (
              <details className="assistant-sources">
                <summary>附件与资料选项</summary>
                {!demoMode && (
                  <>
                    <label className="checkline">
                      <input
                        type="checkbox"
                        checked={includeTasks}
                        disabled={locked}
                        onChange={(e) => {
                          newTopic();
                          setIncludeTasks(e.target.checked);
                        }}
                      />
                      附带我勾选的待办
                    </label>
                    {includeTasks && (
                      <TaskSourcesPicker
                        selected={taskIds}
                        notes={scope === "all" ? undefined : sources.ids}
                        disabled={locked}
                        onChange={(ids) => {
                          newTopic();
                          setTaskIds(ids);
                        }}
                      />
                    )}
                    {pdfIds.map((id) => (
                      <div key={id}>
                        <label>
                          {sources.assets.find((a) => a.id === id)?.name || id} ·
                          PDF 页码
                          <input
                            className="form-input"
                            disabled={locked}
                            placeholder="1-2,4"
                            value={pageInputs[id] || ""}
                            onChange={(e) => {
                              newTopic();
                              setPageInputs({
                                ...pageInputs,
                                [id]: e.target.value,
                              });
                            }}
                          />
                        </label>
                        <button
                          disabled={locked}
                          onClick={() => {
                            newTopic();
                            setPdfIds(pdfIds.filter((i) => i !== id));
                          }}
                        >
                          移除此附件
                        </button>
                      </div>
                    ))}
                    <p className="inline-note">
                      这里只列出当前范围内已加载的
                      PDF。找不到附件时，请先打开所属笔记，再从侧栏返回助手。
                    </p>
                    <PdfSources
                      assets={sources.assets}
                      selected={pdfIds}
                      disabled={locked}
                      onChange={(ids) => {
                        newTopic();
                        setPdfIds(ids);
                      }}
                    />
                  </>
                )}
                <details className="scope-preview">
                  <summary>本次可查阅 {sources.notes.length} 篇笔记</summary>
                  <p className="inline-note">
                    模型会按问题检索下面范围的资料，每次最多 8 份来源（含 PDF
                    页和待办），回答列出实际引用。不会自动修改笔记、目录或标签。
                  </p>
                  <ul>
                    {sources.notes.map((n) => (
                      <li key={n.id}>
                        {n.title}{" "}
                        <small>
                          {folderPath(data!.folders, n.folderId, n.section)}
                        </small>
                      </li>
                    ))}
                  </ul>
                </details>
              </details>
            )}
            {!demoMode && (
              <label className="assistant-review">
                <input
                  type="checkbox"
                  checked={reviewBeforeSend}
                  onChange={(event) => {
                    setReviewBeforeSend(event.target.checked);
                    localStorage.setItem(
                      reviewKey,
                      String(event.target.checked),
                    );
                  }}
                />
                每次发送前预览资料
              </label>
            )}
            <button className="primary" onClick={() => setSettingsOpen(false)}>
              完成设置
            </button>
          </Modal>
        )}
        <ErrorMessage message={error} />
        <div
          className="conversation"
          aria-label="问答记录"
          ref={scroll}
          onScroll={() => {
            const el = scroll.current;
            if (el)
              followBottom.current =
                el.scrollHeight - el.scrollTop - el.clientHeight < 100;
          }}
        >
          {older && (
            <button
              className="text-button older-messages"
              disabled={loadingOlder}
              onClick={() => void loadOlder()}
            >
              {loadingOlder ? "正在读取…" : "查看更早的消息"}
            </button>
          )}
          {historyLoading && <p role="status">正在读取对话…</p>}
          {enabled && !entries.length && !historyLoading && (
            <div className="assistant-welcome">
              <Icon name="spark" />
              <h2>
                {includeGlobal
                  ? "想跨资料查找什么？"
                  : exact
                    ? "想了解这些资料的哪些内容？"
                    : "想从资料中找到什么？"}
              </h2>
              <p>
                {includeGlobal
                  ? "跨笔记、任务和项目提问，回答下方可查看依据。"
                  : exact
                    ? "只使用你选中的资料，回答会标明引用来源。"
                    : "从笔记中查找答案，或选择任务和项目一起分析。"}
              </p>
              <div className="prompt-suggestions">
                {includeGlobal && (
                  <button
                    className="secondary"
                    disabled={
                      !!question.trim() &&
                      !Object.values(workflowPrompts).includes(question)
                    }
                    onClick={() => {
                      chooseWorkflow("general");
                      setQuestion(
                        "总结近一年的任务进展，梳理未完成的事项并给出下一步建议。",
                      );
                      input.current?.focus();
                    }}
                  >
                    <Icon name="tasks" />
                    任务总结
                  </button>
                )}
                {(["compare", "decisions", "weekly"] as const).map((key) => (
                  <button
                    className="secondary"
                    key={key}
                    onClick={() => {
                      chooseWorkflow(key);
                      input.current?.focus();
                    }}
                  >
                    <Icon
                      name={
                        {
                          compare: "layers",
                          decisions: "history",
                          weekly: "calendar",
                        }[key]
                      }
                    />
                    {conversationPurposes[key]}
                  </button>
                ))}
              </div>
            </div>
          )}
          <ConversationMessages
            entries={entries}
            busy={busy}
            elapsed={elapsed}
            ready={ready}
            locked={locked}
            timezone={data!.preferences.timezone}
            setEvidence={(e) => {
              const row = entries.find((i) => i.answer?.evidence.includes(e));
              if (row) setCitation({ request: row.id, id: e.id });
            }}
            setError={setError}
            reselect={(text) => {
              setQuestion((current) => current || text);
              if (exact) {
                setMaterialOpen(true);
                return;
              }
              setReselecting(true);
              setDraftScope("selected");
              setDraftSelected([]);
              setSettingsOpen(false);
              setScopeOpen(true);
            }}
            retryGlobal={
              !demoMode && enabled
                ? async (text) => {
                    if (
                      question.trim() &&
                      question.trim() !== text &&
                      !(await discard(
                        "用原问题替换正在输入的内容？",
                        "替换输入",
                      ))
                    )
                      return;
                    chooseGlobal(true);
                    setQuestion(text);
                    input.current?.focus();
                  }
                : undefined
            }
            submit={submit}
          />
        </div>
        {!demoMode && enabled && (
          <div className="question-scope">
            <button
              type="button"
              role="switch"
              aria-checked={includeGlobal}
              aria-describedby="global-help"
              disabled={locked || sessionReadOnly}
              onClick={() => chooseGlobal(!includeGlobal)}
            >
              <span aria-hidden="true" />
              全局依据
            </button>
            <small id="global-help" aria-live="polite">
              {includeGlobal
                ? changesSession
                  ? "发送时另开全局对话，后续提问沿用此范围"
                  : "持续检索笔记、任务、计划和项目等资料"
                : globalSession
                  ? "重新开启可继续本对话，关闭时另开对话"
                  : "开启后可跨笔记、任务和项目提问"}
            </small>
          </div>
        )}
        {(enabled || !!question || pending || waiting) && (
          <form
            className="question-input"
            onSubmit={(e) => {
              e.preventDefault();
              void submit();
            }}
          >
            <textarea
              ref={input}
              aria-label="问题"
              maxLength={8000}
              onKeyDown={(e) => {
                if (isEnter(e) && !e.shiftKey) {
                  e.preventDefault();
                  void submit();
                }
              }}
              value={question}
              onChange={(e) => setQuestion(e.target.value)}
              placeholder={
                sessionReadOnly
                  ? "请先新建对话，再使用当前账号提问"
                  : includeGlobal
                    ? "向知识库提问…"
                    : "输入问题…"
              }
            />
            {pending || waiting ? (
              <button
                type="button"
                className="secondary"
                onClick={() => {
                  if (pending) pending.controller.abort();
                  else {
                    const saved = entries.find((e) =>
                      ["queued", "generating"].includes(e.status),
                    );
                    if (saved)
                      void write(`/ai/requests/${saved.id}/cancel`)
                        .then(() => {
                          if (sessionId !== activeSession.current) return;
                          setEntries((old) =>
                            old.map((e) =>
                              e.id === saved.id
                                ? { ...e, status: "cancelled" }
                                : e,
                            ),
                          );
                        })
                        .catch((e) => {
                          if (sessionId === activeSession.current)
                            setError(e.message);
                        });
                  }
                }}
              >
                停止回答
              </button>
            ) : (
              <button
                className="primary send-question"
                aria-label="发送问题"
                title="发送问题"
                disabled={!question.trim() || locked || !ready || empty}
              >
                <Icon name="up" />
              </button>
            )}
          </form>
        )}
        {enabled && (
          <p className="composer-help">
            <span>Enter 发送 · Shift + Enter 换行 · </span>
            {reviewBeforeSend ? "发送前会预览资料" : "相关资料将发送给所选模型"}
          </p>
        )}
      </div>
      {materialOpen && (
        <MaterialPicker
          initial={materials}
          includeArchived={includeArchived}
          onClose={() => setMaterialOpen(false)}
          onConfirm={(rows) => {
            const ids = (kind: Choice["kind"]) =>
              rows.filter((r) => r.kind === kind).map((r) => r.id);
            newTopic();
            chooseGlobal(false);
            setScope("objects");
            setSelected(ids("note"));
            setTaskIds(ids("task"));
            setIncludeTasks(ids("task").length > 0);
            setProjectIds(ids("project"));
            setPdfIds([]);
            setPageInputs({});
            setCollectionId(undefined);
            setMaterialOpen(false);
            setNotice("");
            requestAnimationFrame(() => input.current?.focus());
          }}
        />
      )}
      {scopeOpen && (
        <Modal title="问答范围" onClose={() => setScopeOpen(false)}>
          <p>新问题使用所选范围，已有回答保留原范围标识。</p>
          <ScopePicker
            includeArchived={includeArchived}
            value={draftScope}
            selected={draftSelected}
            onChange={setDraftScope}
            onSelect={setDraftSelected}
          />
          <button
            className="primary"
            disabled={draftScope === "selected" && !draftSelected.length}
            onClick={() => {
              if (reselecting || exact) {
                setProjectIds([]);
                setPdfIds([]);
                setPageInputs({});
                setTaskIds([]);
                setIncludeTasks(false);
              }
              setCollectionId(undefined);
              chooseGlobal(false);
              setScope(draftScope);
              setSelected(draftSelected);
              newTopic();
              setScopeOpen(false);
            }}
          >
            确认范围
          </button>
        </Modal>
      )}
      {evidence && !evidence.unavailable && (
        <Modal side title="来源段落" onClose={() => setCitation(undefined)}>
          <h3>{evidence.title}</h3>
          <small>{evidence.path}</small>
          <p className="inline-note">
            来源版本 {evidence.revision}
            {evidence.metadata?.updated_at
              ? ` · 笔记修改时间 ${new Date(evidence.metadata.updated_at).toLocaleString("zh-CN")}`
              : ""}
            {evidence.metadata?.partial ? " · 本次只读取相关片段" : ""}
          </p>
          <blockquote
            style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}
          >
            {evidence.quote}
          </blockquote>
          {evidence.sourceKind === "pdf" ? (
            <a
              className="primary"
              href={`/api/v1/assets/${evidence.assetId}/pdf#page=${evidence.page}`}
              target="_blank"
              rel="noreferrer"
            >
              打开 PDF 第 {evidence.page} 页
            </a>
          ) : evidence.sourceKind === "project" ? (
            <button
              className="primary"
              onClick={() => navigate(`/projects/${evidence.projectId}`)}
            >
              打开来源项目
            </button>
          ) : evidence.sourceKind === "task" ? (
            <button
              className="primary"
              onClick={() => navigate(`/planner?task=${evidence.taskId}`)}
            >
              打开来源待办
            </button>
          ) : evidence.noteId &&
            (!evidence.sourceKind || evidence.sourceKind === "note") ? (
            <>
              <p className="inline-note">显示回答时引用的资料快照。</p>
              <button
                className="primary"
                onClick={() =>
                  navigate(
                    `/notes/${evidence.noteId}?highlight=${encodeURIComponent(evidence.quote.slice(0, 40))}`,
                  )
                }
              >
                打开来源笔记
              </button>
            </>
          ) : (
            <p className="inline-note">这是本次回答引用的只读资料快照。</p>
          )}
        </Modal>
      )}
    </section>
  );
}

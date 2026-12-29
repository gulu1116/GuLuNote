import { Sidebar, useSectionCounts } from "./Sidebar";
import { ReminderCenter } from "./Reminders";
import { CaptureButton, useCaptureSync } from "../captures";
import { WorkspaceTools, ToolSlot, ReferenceContext } from "./WorkspaceTools";
import { ConflictNotice } from "./WorkspaceRoute";
import { workspace, shortcut, type WorkspacePosition } from "../data/workspace";
import { api, capabilities, recoveryScope } from "../data/session";
import { prepareLeave } from "../data/pending-editor";
import { routeLabel } from "../lib/routes";
import { resolveCreated } from "../data/repository";
import {
  lazy,
  Suspense,
  useEffect,
  useId,
  useState,
  useLayoutEffect,
  useMemo,
  useRef,
} from "react";
import { useLocation, useNavigate, Outlet } from "react-router-dom";
import { useLibrary } from "../data/context";
import { useAppearance } from "../hooks/appearance";
import { type Section, uid } from "../data/types";
import { Icon, ErrorMessage, Modal } from "./Primitives";
import { ResizeHandle, usePanelWidth, useAvailableWidth } from "./ResizeHandle";
const ReferencePane = lazy(() => import("./ReferencePane"));
export function AppShell() {
  useCaptureSync();
  const { data, loading, error, disconnected, reload, run, mode, notify } =
    useLibrary();
  const { prefs, setPrefs, storageError } = useAppearance();
  const themeGroup = useId();
  const navigate = useNavigate(),
    location = useLocation();
  const [collapsed, setCollapsed] = useState(() => {
      try {
        return localStorage.getItem("gulunote.navCollapsed") === "true";
      } catch {
        return false;
      }
    }),
    [menu, setMenu] = useState(false),
    [creating, setCreating] = useState(false),
    [query, setQuery] = useState("");
  const path = location.pathname;
  const viewport = useAvailableWidth("body");
  const [navWidth, setNavWidth] = usePanelWidth(
    "navigation",
    228,
    180,
    Math.max(180, Math.min(360, viewport - 520)),
  );
  const [refNote, reference] = useState<{ id: string; scope: string }>();
  const activeReference =
    refNote?.scope === recoveryScope() ? refNote.id : undefined;
  function openReference(id: string, anchor?: HTMLElement) {
    if (anchor) toolsTrigger.current = anchor;
    reference({ id, scope: recoveryScope() });
    setTools(true);
  }
  const [tools, setTools] = useState(false);
  const [slot, setSlot] = useState<HTMLElement | null>(null);
  const [toolWidth, setToolWidth] = usePanelWidth(
    "workspace.tools",
    320,
    280,
    440,
  );
  const [, redraw] = useState(0);
  const local = workspace();
  const folded = collapsed || viewport <= 1100;
  const docked =
    tools &&
    viewport >= 1280 &&
    viewport - (folded ? 0 : navWidth + 6) - toolWidth - 54 >= 600;
  const toolsTrigger = useRef<HTMLElement | null>(null);
  const restoreFocus = useRef(false);
  const closeTools = () => {
    reference(undefined);
    setTools(false);
    restoreFocus.current = true;
  };
  useLayoutEffect(() => {
    if (tools || !restoreFocus.current) return;
    restoreFocus.current = false;
    const button = toolsTrigger.current;
    if (button?.getClientRects().length) button.focus({ preventScroll: true });
    else
      Array.from(document.querySelectorAll<HTMLElement>("[data-tools]"))
        .find((e) => e.getClientRects().length)
        ?.focus({ preventScroll: true });
  }, [tools]);
  const panelRef = useRef<HTMLElement>(null);
  const overlay = tools && !!data && !docked;
  useLayoutEffect(() => {
    if (!tools) return;
    const panel = panelRef.current;
    if (panel) {
      panel.scrollTop = 0;
      panel.focus({ preventScroll: true });
    }
  }, [tools, activeReference, overlay]);
  const toggleTools = (
    <button
      className="secondary tools-toggle"
      data-tools
      aria-expanded={tools}
      onClick={(e) => {
        toolsTrigger.current = e.currentTarget;
        if (tools) closeTools();
        else setTools(true);
      }}
    >
      <Icon name="panel" />
      工具
    </button>
  );
  useEffect(() => {
    const refresh = () => redraw((n) => n + 1);
    window.addEventListener("gulunote:layout", refresh);
    window.addEventListener("storage", refresh);
    return () => {
      window.removeEventListener("gulunote:layout", refresh);
      window.removeEventListener("storage", refresh);
    };
  }, []);
  const scroll = useRef(new Map<string, WorkspacePosition>());
  const position = useMemo<WorkspacePosition>(
    () => scroll.current.get(location.key) ?? { top: 0 },
    [location.key],
  );
  useLayoutEffect(() => {
    const node = document.querySelector<HTMLElement>(".workspace")!;
    const { top } = position;
    // By cleanup time React may already have removed the outgoing page.
    const remember = () => {
      position.top = node.scrollTop;
    };
    node.scrollTop = top;
    node.addEventListener("scroll", remember);
    const frame = requestAnimationFrame(() => {
      node.scrollTop = top;
    });
    return () => {
      cancelAnimationFrame(frame);
      node.removeEventListener("scroll", remember);
      const history = scroll.current;
      history.set(location.key, position);
      if (history.size > 50) history.delete(history.keys().next().value!);
    };
  }, [location.key, position]);
  const label = routeLabel(path);
  // 切换到另一个模块时页面淡入、标题轻微上移。只改透明度和标题位移，
  // 页面里固定定位的面板不受影响；同一模块内切换目录、笔记或标签页不播放。
  const section = path.split("/")[1] || "";
  const ready = !!data;
  useLayoutEffect(() => {
    const main = document.getElementById("main-content");
    if (
      !ready ||
      !main ||
      typeof main.animate !== "function" ||
      document.body.classList.contains("reduce-motion") ||
      window.matchMedia?.("(prefers-reduced-motion: reduce)").matches
    )
      return;
    const easing = "cubic-bezier(0.2, 0.8, 0.2, 1)";
    const pages = Array.from(main.children).filter(
      (el): el is HTMLElement =>
        el instanceof HTMLElement &&
        !el.matches(".mobile-head, .topbar, .footer"),
    );
    const animations = pages.map((el) =>
      el.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 220, easing }),
    );
    const head = pages
      .map((el) =>
        el.matches(".page-head")
          ? el
          : el.querySelector<HTMLElement>(".page-head"),
      )
      .find(Boolean);
    if (head)
      animations.push(
        head.animate(
          [{ transform: "translateY(6px)" }, { transform: "none" }],
          { duration: 320, easing },
        ),
      );
    return () => animations.forEach((a) => a.cancel());
  }, [section, ready]);
  useEffect(() => {
    setMenu(false);
    if (
      !activeReference ||
      !docked ||
      !/^\/(notes|sections|library|inbox|home|search)(\/|$)/.test(path)
    ) {
      reference(undefined);
      setTools(false);
    }
    window.scrollTo(0, 0);
    document.title = `${label} · GuLuNote`;
    document
      .querySelector<HTMLElement>(".nav-scroll [aria-current=page]")
      ?.scrollIntoView({ block: "nearest" });
  }, [path, label]);
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if (
        e.defaultPrevented ||
        e.isComposing ||
        document.querySelector("dialog[open],[role=menu]")
      )
        return;
      if (e.key === "Escape" && tools) {
        closeTools();
        e.preventDefault();
        return;
      }
      if (
        local.shortcut &&
        shortcut(e) === local.shortcut &&
        !(e.target as Element).closest?.(
          "input,textarea,[contenteditable=true]",
        )
      ) {
        e.preventDefault();
        void create();
        return;
      }
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        const input =
          document.querySelector<HTMLInputElement>(".search-form input") ??
          document.querySelector<HTMLInputElement>(".side-search input");
        if (input && input.getClientRects().length) {
          input.focus();
          input.select();
        } else navigate("/search");
      }
    };
    // 手机先退出输入焦点，再关闭工具。顶层对话框和菜单保留自己的 Esc。
    const mobileBack = (e: KeyboardEvent) => {
      if (
        e.key !== "Escape" ||
        !tools ||
        viewport >= 768 ||
        e.isComposing ||
        document.querySelector(
          "dialog[open],[role=menu],.cm-tooltip-autocomplete",
        )
      )
        return;
      e.preventDefault();
      e.stopPropagation();
      const editor = (e.target as HTMLElement).closest<HTMLElement>(
        "input,textarea,[contenteditable=true]",
      );
      if (editor) editor.blur();
      else closeTools();
    };
    document.addEventListener("keydown", mobileBack, true);
    document.addEventListener("keydown", key);
    return () => {
      document.removeEventListener("keydown", mobileBack, true);
      document.removeEventListener("keydown", key);
    };
  });
  const create = async () => {
    if (creating) return;
    setCreating(true);
    const bits = path.split("/");
    const currentNote =
      bits[1] === "notes"
        ? data?.notes.find((n) => n.id === bits[2])
        : undefined;
    const section = (currentNote?.section ||
      (bits[1] === "sections" ? bits[2] : "inbox")) as Section;
    const folderId =
      currentNote?.folderId ||
      (bits[3] === "folders" && bits[4] !== "root" && bits[4] !== "favorites"
        ? bits[4]
        : null);
    const id = uid();
    try {
      if (
        (await prepareLeave("create")).some((r) => r.status === "needs-action")
      )
        return;
      if (
        folderId &&
        bits[1] === "sections" &&
        capabilities()?.templates_enabled
      ) {
        const folder = encodeURIComponent(folderId);
        const { nearest } = await api(
          "/templates?binding_only=true&folder_id=" + folder,
        ).catch(() => {
          notify("未能读取目录模板，将使用空白笔记。");
          return { nearest: null };
        });
        if (nearest) {
          navigate("/templates?folder=" + folder);
          return;
        }
      }
      await run({
        type: "note.create",
        note: {
          id,
          title: "未命名笔记",
          body: "",
          section,
          folderId,
          tags: [],
          pinned: false,
          favorite: false,
          createdAt: new Date().toISOString(),
          updatedAt: new Date().toISOString(),
          revision: 1,
        },
      });
      navigate(`/notes/${resolveCreated(id)}`);
    } catch {
    } finally {
      setCreating(false);
    }
  };
  const nav = (
    text: string,
    icon: string,
    to: string,
    active: boolean,
    count?: number,
  ) => (
    <button
      key={text}
      className={`nav ${active ? "active" : ""}`}
      aria-current={active ? "page" : undefined}
      onClick={() => {
        setMenu(false);
        navigate(to);
      }}
    >
      <Icon name={icon} />
      <span>{text}</span>
      {count !== undefined && <small>{count}</small>}
    </button>
  );
  const count = useSectionCounts();
  const newButton = (
    <button
      className="primary"
      disabled={creating || !data}
      onClick={() => void create()}
    >
      <Icon name="plus" />
      {creating ? "正在新建" : "新建笔记"}
    </button>
  );
  const quick = capabilities()?.capture_enabled && (
    <CaptureButton
      sourceId={path.startsWith("/notes/") ? path.split("/")[2] : undefined}
    />
  );
  const navigation = <Sidebar nav={nav} count={count} />;
  const settings = nav(
    "设置与数据",
    "settings",
    "/settings",
    path.startsWith("/settings"),
  );
  return (
    <>
      <ReminderCenter />
      <a className="skip-link" href="#main-content">
        跳到主要内容
      </a>
      <div
        className={`shell ${folded ? "nav-collapsed" : ""} ${docked ? "tools-docked" : ""}`}
        style={{
          gridTemplateColumns:
            (folded ? "0px 0px" : navWidth + "px 6px") +
            " minmax(0,1fr)" +
            (docked ? " 6px " + toolWidth + "px" : ""),
        }}
      >
        <aside className="sidebar glass" inert={overlay} aria-label="主导航">
          <button className="brand" onClick={() => navigate("/home")}>
            <Icon name="book" />
            GuLuNote
          </button>
          <form
            onKeyDown={(e) => {
              if (e.key === "Enter" && e.nativeEvent.isComposing)
                e.preventDefault();
            }}
            onSubmit={(e) => {
              e.preventDefault();
              navigate("/search?q=" + encodeURIComponent(query));
            }}
          >
            <label className="search side-search">
              <Icon name="search" />
              <input
                placeholder="搜索你的知识"
                aria-label="搜索你的知识"
                value={query}
                onKeyDown={(e) => {
                  if (e.key === "Escape" && !e.nativeEvent.isComposing) {
                    if (query) setQuery("");
                    else e.currentTarget.blur();
                  }
                }}
                onChange={(e) => setQuery(e.target.value)}
              />
              <kbd>{navigator.platform.includes("Mac") ? "⌘" : "Ctrl"} K</kbd>
            </label>
          </form>
          <div className="nav-scroll">{navigation}</div>
          <div className="nav-tail">
            {settings}
            <div
              className="theme-options"
              role="radiogroup"
              aria-label="外观模式"
            >
              {(
                [
                  ["system", "跟随系统"],
                  ["light", "浅色"],
                  ["dark", "深色"],
                ] as const
              ).map(([value, label]) => (
                <label key={value}>
                  <input
                    type="radio"
                    name={themeGroup}
                    value={value}
                    checked={prefs.colorMode === value}
                    onChange={() => setPrefs({ ...prefs, colorMode: value })}
                  />
                  <span>{label}</span>
                </label>
              ))}
            </div>
            <div className="sidebar-foot">
              <span
                className={`status-dot ${mode === "demo" ? "demo-dot" : disconnected ? "error-dot" : ""}`}
              />
              {mode === "demo"
                ? "浏览器演示 · 本机保存"
                : loading
                  ? "正在连接服务"
                  : disconnected
                    ? "连接已中断，正在重试"
                    : "服务已连接"}
              <button
                className="text-button"
                onClick={() =>
                  window.dispatchEvent(new Event("gulunote:recovery"))
                }
              >
                同步与草稿
              </button>
              <div className="demo-caption">
                {mode === "demo"
                  ? "演示数据 · 可编辑与保存"
                  : "GuLuNote · 个人知识库"}
              </div>
            </div>
          </div>
        </aside>
        <ResizeHandle
          label="调整导航宽度"
          value={navWidth}
          onChange={setNavWidth}
          min={180}
          max={360}
          reset={228}
        />
        <main className="workspace" inert={overlay} id="main-content">
          <div className="mobile-head">
            <div className="mobile-brand">
              <button
                className="icon-btn"
                aria-label="GuLuNote 知识库导航"
                aria-expanded={menu}
                onClick={() => setMenu(true)}
              >
                <Icon name="menu" />
              </button>
              <button
                className="brand"
                aria-label="返回工作台"
                onClick={() => navigate("/home")}
              >
                GuLuNote
              </button>
            </div>
            <div>
              {viewport >= 768 && (
                <button
                  className="icon-btn"
                  aria-label="搜索笔记"
                  onClick={() => navigate("/search")}
                >
                  <Icon name="search" />
                </button>
              )}
              {viewport >= 768 && quick}
              {toggleTools}
              <button
                className="icon-btn"
                aria-label="新建笔记"
                disabled={!data || creating}
                onClick={() => void create()}
              >
                <Icon name="plus" />
              </button>{" "}
              <button
                className="icon-btn"
                aria-label="打开设置"
                onClick={() => navigate("/settings")}
              >
                <Icon name="settings" />
              </button>
            </div>
          </div>
          <div className="topbar">
            <div className="action-row">
              <button
                className="icon-btn"
                aria-label={collapsed ? "展开导航" : "收起导航"}
                aria-expanded={!collapsed}
                onClick={() => {
                  setCollapsed(!collapsed);
                  try {
                    localStorage.setItem(
                      "gulunote.navCollapsed",
                      String(!collapsed),
                    );
                  } catch {
                    /* 当前窗口仍可折叠 */
                  }
                }}
              >
                <Icon name="menu" />
              </button>
              <span className="breadcrumb">{label}</span>
            </div>
            <div className="top-actions">
              {folded && (
                <button
                  className="icon-btn"
                  aria-label="搜索笔记"
                  onClick={() => navigate("/search")}
                >
                  <Icon name="search" />
                </button>
              )}
              {quick}
              {toggleTools}
              {newButton}
              {folded && (
                <button
                  className="icon-btn"
                  aria-label="打开设置"
                  onClick={() => navigate("/settings")}
                >
                  <Icon name="settings" />
                </button>
              )}
            </div>
          </div>
          <ConflictNotice />
          {location.state?.startupFailed && (
            <p role="alert">
              启动目标不可用，已保留原选择。
              <button
                className="text-button"
                onClick={() => navigate("/settings/features")}
              >
                重新选择启动页
              </button>
            </p>
          )}
          {storageError && <ErrorMessage message={storageError} />}
          <ErrorMessage message={error} retry={() => void reload()} />
          {loading && !data ? (
            <div
              className="content-panel glass"
              role="status"
              aria-label="正在读取内容"
            >
              <div className="skeleton" />
              <div className="skeleton" />
              <p>正在读取内容…</p>
            </div>
          ) : data ? (
            <ToolSlot.Provider value={slot}>
              <ReferenceContext.Provider value={openReference}>
                <Outlet context={{ createNote: create, creating, position }} />
              </ReferenceContext.Provider>
            </ToolSlot.Provider>
          ) : (
            <div className="content-panel glass">
              <h1>暂时没有读到内容</h1>
              <p>检查本地服务后重新连接，当前页面不会替换为演示数据。</p>
              <button className="secondary" onClick={() => void reload()}>
                重试连接
              </button>
            </div>
          )}
          <footer className="footer">
            <span>
              GuLuNote · {mode === "demo" ? "浏览器演示" : "个人知识库"}
            </span>
            <span>风月不言说</span>
          </footer>
        </main>
        {docked && (
          <ResizeHandle
            label="调整工具宽度"
            value={toolWidth}
            min={280}
            max={440}
            reverse
            onChange={setToolWidth}
            reset={320}
          />
        )}
        {tools && data && !docked && (
          <button
            type="button"
            className="tool-shade"
            onClick={closeTools}
            aria-label="关闭工具面板"
            tabIndex={-1}
          />
        )}
        {tools && data && (
          <aside
            className={
              "workspace-tools glass " +
              (docked ? "dock" : viewport < 768 ? "bottom" : "drawer")
            }
            style={{ width: viewport < 768 ? "100%" : toolWidth }}
            ref={panelRef}
            tabIndex={-1}
            aria-label={activeReference ? "参考笔记" : "上下文工具"}
          >
            {activeReference ? (
              <Suspense fallback={<p role="status">正在打开参考笔记…</p>}>
                <ReferencePane
                  key={activeReference}
                  id={activeReference}
                  close={closeTools}
                  back={() => reference(undefined)}
                />
              </Suspense>
            ) : (
              <WorkspaceTools
                close={closeTools}
                create={() => void create()}
                slot={setSlot}
                reference={openReference}
              />
            )}
          </aside>
        )}
      </div>
      <nav className="bottom-nav" inert={overlay} aria-label="手机导航">
        {nav(
          "笔记",
          "book",
          "/library",
          path === "/library" ||
            path.startsWith("/notes/") ||
            path.startsWith("/sections/") ||
            path === "/inbox",
        )}
        {nav("搜索", "search", "/search", path === "/search")}
        {quick}
        {local.planner !== false
          ? nav("计划", "calendar", "/planner", path === "/planner")
          : nav("工作台", "home", "/home", path === "/home")}
        {capabilities()?.ai || mode === "demo" ? (
          nav("AI 问答", "spark", "/assistant", path === "/assistant")
        ) : (
          <button
            className="mobile-more"
            aria-expanded={menu}
            onClick={() => setMenu(true)}
          >
            <Icon name="menu" />
            更多
          </button>
        )}
      </nav>

      {menu && (
        <Modal title="我的知识库" onClose={() => setMenu(false)}>
          <nav className="mobile-menu-grid" aria-label="知识库导航">
            {nav("搜索", "search", "/search", path === "/search")}
            {navigation}
            {settings}
          </nav>
        </Modal>
      )}
    </>
  );
}

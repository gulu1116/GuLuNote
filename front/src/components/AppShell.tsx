import { resolveCreated } from "../data/repository";
import { useEffect, useState, type ReactNode } from "react";
import { useLocation, useNavigate, Outlet } from "react-router-dom";
import { useLibrary } from "../data/context";
import { useAppearance } from "../hooks/appearance";
import { sectionNames, type Section, uid } from "../data/types";
import { Icon, ErrorMessage, Modal } from "./Primitives";
import { ResizeHandle, usePanelWidth, useAvailableWidth } from "./ResizeHandle";
export function AppShell() {
  const { data, loading, error, reload, run, mode } = useLibrary();
  const { prefs, setPrefs, storageError } = useAppearance();
  const navigate = useNavigate(),
    location = useLocation();
  const [collapsed, setCollapsed] = useState(false),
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
  const label =
    path === "/home"
      ? "工作台"
      : path === "/library"
        ? "全部笔记"
        : path.startsWith("/sections") || path === "/inbox"
          ? "我的知识库"
          : path === "/organize"
            ? "整理笔记"
            : path === "/archive"
              ? "已归档"
              : path === "/trash"
                ? "回收站"
                : path.startsWith("/notes")
                  ? "笔记"
                  : path.startsWith("/search")
                    ? "搜索"
                    : path.startsWith("/planner")
                      ? "计划与待办"
                      : path.startsWith("/assistant")
                        ? "AI 助手"
                        : path.startsWith("/activity")
                          ? "后台任务"
                          : "设置与数据";
  useEffect(() => {
    setMenu(false);
    window.scrollTo(0, 0);
    document.title = `${label} · GuLuNote`;
  }, [path, label]);
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        const input =
          document.querySelector<HTMLInputElement>(".side-search input");
        if (input && input.getClientRects().length) input.focus();
        else navigate("/search");
      }
    };
    document.addEventListener("keydown", key);
    return () => document.removeEventListener("keydown", key);
  }, [navigate]);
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
      onClick={() => navigate(to)}
    >
      <Icon name={icon} />
      <span>{text}</span>
      {count !== undefined && <small>{count}</small>}
    </button>
  );
  const sections = () =>
    (Object.keys(sectionNames) as Section[]).map((s) =>
      nav(
        sectionNames[s],
        s,
        s === "inbox" ? "/inbox" : `/sections/${s}/folders/root`,
        s === "inbox" ? path === "/inbox" : path.includes(`/sections/${s}`),
        data?.notes.filter((n) => n.section === s && !n.archivedAt).length,
      ),
    );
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
  return (
    <>
      <a className="skip-link" href="#main-content">
        跳到主要内容
      </a>
      <div
        className={`shell ${collapsed ? "nav-collapsed" : ""}`}
        style={{
          gridTemplateColumns: collapsed
            ? "0px 0px minmax(0,1fr)"
            : `${navWidth}px 6px minmax(0,1fr)`,
        }}
      >
        <aside className="sidebar glass" aria-label="主导航">
          <button className="brand" onClick={() => navigate("/home")}>
            <Icon name="book" />
            GuLuNote
          </button>
          <form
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
                onChange={(e) => setQuery(e.target.value)}
              />
              <kbd>{navigator.platform.includes("Mac") ? "⌘" : "Ctrl"} K</kbd>
            </label>
          </form>
          {nav("工作台", "home", "/home", path === "/home")}
          {nav(
            "计划与待办",
            "calendar",
            "/planner?view=day",
            path === "/planner",
          )}
          {nav("AI 助手", "spark", "/assistant", path === "/assistant")}
          {nav("全部笔记", "book", "/library", path === "/library")}
          <div className="nav-title">我的知识库</div>
          {sections()}
          <div className="nav-tail">
            {nav("整理记录", "spark", "/organize", path === "/organize")}
            {nav("已归档", "archive", "/archive", path === "/archive")}
            {nav("回收站", "trash", "/trash", path === "/trash")}
            {nav("后台任务", "calendar", "/activity", path === "/activity")}
            {nav(
              "设置与数据",
              "settings",
              "/settings",
              path.startsWith("/settings"),
            )}
            <label className="theme-choice">
              <Icon name="half" />
              <select
                aria-label="外观模式"
                value={prefs.colorMode}
                onChange={(e) =>
                  setPrefs({
                    ...prefs,
                    colorMode: e.target.value as typeof prefs.colorMode,
                  })
                }
              >
                <option value="system">跟随系统</option>
                <option value="light">浅色</option>
                <option value="dark">深色</option>
              </select>
            </label>
            <div className="sidebar-foot">
              <span
                className={`status-dot ${mode === "demo" ? "demo-dot" : error ? "error-dot" : ""}`}
              />
              {mode === "demo"
                ? "浏览器演示 · 本机保存"
                : loading
                  ? "正在连接本地服务"
                  : error
                    ? "本地服务不可达"
                    : "本地服务已连接"}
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
        <main className="workspace" id="main-content">
          <div className="mobile-head">
            <button
              className="brand"
              aria-label="GuLuNote 知识库导航"
              onClick={() => setMenu(true)}
            >
              <Icon name="book" />
              GuLuNote
            </button>
            <div>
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
                onClick={() => setCollapsed(!collapsed)}
              >
                <Icon name="menu" />
              </button>
              <span className="breadcrumb">{label}</span>
            </div>
            <div className="top-actions">
              {newButton}
              <button
                className="icon-btn"
                aria-label="打开设置"
                onClick={() => navigate("/settings")}
              >
                <Icon name="settings" />
              </button>
            </div>
          </div>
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
            <Outlet />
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
      </div>
      <nav className="bottom-nav" aria-label="手机导航">
        {[
          ["笔记", "book", "/home"],
          ["搜索", "search", "/search"],
          ["计划", "calendar", "/planner"],
          ["助手", "spark", "/assistant"],
        ].map(([t, i, url]) => (
          <button
            key={url}
            className={
              (
                url === "/home"
                  ? !["/search", "/planner", "/assistant"].includes(path)
                  : path === url
              )
                ? "active"
                : ""
            }
            onClick={() => navigate(url)}
          >
            <Icon name={i} />
            {t}
          </button>
        ))}
      </nav>

      {menu && (
        <Modal title="我的知识库" onClose={() => setMenu(false)}>
          <div onClick={() => setMenu(false)}>
            {sections()}
            {nav("设置与数据", "settings", "/settings", false)}
            {nav("整理记录", "spark", "/organize", path === "/organize")}
            {nav("已归档", "archive", "/archive", path === "/archive")}
            {nav("回收站", "trash", "/trash", path === "/trash")}
            {nav("后台任务", "calendar", "/activity", false)}
          </div>
        </Modal>
      )}
    </>
  );
}

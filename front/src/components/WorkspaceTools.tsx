import { Icon } from "./Primitives";
import type { Workspace } from "../data/workspace";
import "./tools.css";
import { availableTools } from "../lib/tools";
import { capabilities } from "../data/session";
import { favoritePage } from "../data/listing";
import { createContext, useContext, useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { Link, useLocation } from "react-router-dom";
import { useLibrary } from "../data/context";
import { remember, workspace } from "../data/workspace";

export const ToolSlot = createContext<HTMLElement | null>(null);

export function NoteTools({
  save,
  link,
  disabled,
}: {
  save: () => void;
  link: () => void;
  disabled: boolean;
}) {
  const slot = useContext(ToolSlot);
  const { pathname } = useLocation();
  if (!slot) return null;
  return createPortal(
    <div className="action-row">
      <button className="secondary" disabled={disabled} onClick={save}>
        保存版本
      </button>
      <button className="secondary" onClick={link}>
        关联笔记
      </button>
      {capabilities()?.focus_enabled && pathname.startsWith("/notes/") && (
        <Link to={"/tools/focus?note=" + pathname.split("/")[2]}>开始专注</Link>
      )}
      <button
        className="secondary"
        onClick={() =>
          document
            .querySelector<HTMLElement>(
              ".editor-detail .cm-content,.editor-detail [contenteditable=true],.editor-detail textarea",
            )
            ?.focus()
        }
      >
        继续写作
      </button>
    </div>,
    slot,
  );
}

type Reference = (id: string, anchor?: HTMLElement) => void;
export const ReferenceContext = createContext<Reference | null>(null);
type Header = { id: string; title: string };

function FavoriteNotes({
  reference,
  close,
}: {
  reference: Reference;
  close: () => void;
}) {
  const { data, mode, disconnected } = useLibrary();
  const [rows, setRows] = useState<Header[]>([]);
  const [next, setNext] = useState<string | null>();
  const [busy, wait] = useState(false);
  const [error, fail] = useState("");
  const [attempt, retry] = useState(0);
  const [cursor, after] = useState<string>();
  const prefs = workspace();
  const cached = mode === "demo" || disconnected || !data?.listingGeneration;
  useEffect(() => {
    after(undefined);
    setNext(null);
    setRows([]);
  }, [cached, data?.listingGeneration, attempt]);
  useEffect(() => {
    if (cached) return;
    let live = true;
    wait(true);
    fail("");
    favoritePage(cursor)
      .then((page) => {
        if (!live) return;
        setRows((prev) => (cursor ? [...prev, ...page.items] : page.items));
        setNext(page.next);
      })
      .catch((e) => {
        if (live) fail(e.message);
      })
      .finally(() => {
        if (live) wait(false);
      });
    return () => {
      live = false;
    };
  }, [cached, data?.listingGeneration, attempt, cursor]);
  const favorites = cached
    ? data!.notes.filter((n) => n.favorite && !n.archivedAt)
    : rows;
  const link = ({ id, title }: Header) => (
    <div key={id} className="tool-item">
      <Link to={"/notes/" + encodeURIComponent(id)} onClick={close}>
        <Icon name="book" />
        <span>{title}</span>
      </Link>
      <button
        className="icon-btn"
        title="并排阅读"
        aria-label={"并排阅读" + title}
        onClick={() => reference(id)}
      >
        <Icon name="panel" />
      </button>
    </div>
  );
  return (
    <>
      {cached && mode !== "demo" && <small>仅显示本机缓存的收藏</small>}
      {favorites.map(link)}
      {!cached && busy ? (
        <p role="status">读取收藏…</p>
      ) : !cached && error ? (
        <p role="alert">
          {error}
          <button onClick={() => retry((n) => n + 1)}>重新读取</button>
        </p>
      ) : !favorites.length ? (
        <p className="tools-empty">
          在笔记菜单选择「收藏笔记」，就能在这里快速打开。
        </p>
      ) : !cached && next ? (
        <button className="text-button" onClick={() => after(next)}>
          加载更多收藏
        </button>
      ) : null}
      {prefs.recent && !!prefs.opened?.length && (
        <>
          <h3>最近打开</h3>
          {prefs.opened.map((id) =>
            link({
              id,
              title:
                data!.notes.find((n) => n.id === id)?.title || "核对原笔记",
            }),
          )}
        </>
      )}
    </>
  );
}

export function WorkspaceTools({
  close,
  create,
  slot,
  reference,
}: {
  close: () => void;
  create: () => void;
  slot: (node: HTMLElement | null) => void;
  reference: Reference;
}) {
  const { mode, notify } = useLibrary();
  const { pathname } = useLocation();
  const prefs = workspace();
  const page = prefs.toolTab || "动作";
  const folded = prefs.foldedTools || [];
  const [editing, edit] = useState(false);
  const cap = capabilities();
  const tools = new Map<string, [string, string]>([
    ["/library", ["全部笔记", "book"]],
    ["/inbox", ["待整理", "inbox"]],
    ["/planner", ["计划与待办", "calendar"]],
    ["/knowledge", ["知识与回顾", "study"]],
    ["/assistant", ["AI 问答", "spark"]],
  ]);
  if (cap?.period_enabled || cap?.capture_enabled)
    tools.set("/captures", ["日记录与速记", "journal"]);
  if (cap?.projects_enabled) tools.set("/projects", ["项目与领域", "layers"]);
  if (mode === "api")
    tools.set("/resources", [
      cap?.clips_enabled ? "剪藏与资料" : "资料与成果",
      "archive",
    ]);
  if (cap?.reports_enabled) tools.set("/reports", ["报表与复盘", "chart"]);
  if (cap?.templates_enabled) tools.set("/templates", ["模板", "edit"]);
  for (const [path, title] of availableTools(cap))
    tools.set("/tools/" + path, [title, "timer"]);
  tools.set("/organize", ["整理笔记", "history"]);
  tools.set("/activity", ["后台任务", "activity"]);
  tools.set("/trash", ["回收站", "trash"]);
  tools.set("/settings/features", ["功能管理", "settings"]);
  const saved = prefs.actions || [];
  const pinned = saved.filter((p) => tools.has(p));
  const more = Array.from(tools.keys()).filter((p) => !saved.includes(p));
  function save(patch: Workspace) {
    try {
      remember(patch);
    } catch {
      notify("无法保存本机工具偏好");
    }
  }
  function move(i: number, d: number) {
    const sorted = saved.slice();
    const a = sorted.indexOf(pinned[i]),
      b = sorted.indexOf(pinned[i + d]);
    if (a < 0 || b < 0) return;
    [sorted[a], sorted[b]] = [sorted[b], sorted[a]];
    save({ actions: sorted });
  }
  function item(path: string, i: number) {
    const [title, icon] = tools.get(path)!;
    const pin = saved.includes(path);
    return (
      <div className="tool-item" key={path}>
        <Link
          to={path}
          onClick={close}
          aria-current={path === pathname ? "page" : undefined}
        >
          <Icon name={icon} />
          <span>{title}</span>
        </Link>
        {pin &&
          editing &&
          [-1, 1].map((d) => (
            <button
              key={d}
              className="icon-btn"
              aria-label={(d === -1 ? "上移" : "下移") + title}
              disabled={!pinned[i + d]}
              onClick={() => move(i, d)}
            >
              <Icon name={d === -1 ? "up" : "down"} />
            </button>
          ))}
        <button
          className="icon-btn"
          aria-label={(pin ? "移出常用" : "加入常用") + title}
          title={pin ? "移出常用" : "加入常用"}
          aria-pressed={pin}
          onClick={() =>
            save({
              actions: pin ? saved.filter((p) => p !== path) : [...saved, path],
              foldedTools: pin ? folded : folded.filter((k) => k !== "常用"),
            })
          }
        >
          <Icon name="pin" />
        </button>
      </div>
    );
  }
  function group(title: string, children: React.ReactNode) {
    const open = !folded.includes(title);
    return (
      <section className="tool-group">
        <div>
          <button
            aria-expanded={open}
            onClick={() =>
              save({
                foldedTools: open
                  ? [...folded, title]
                  : folded.filter((f) => f !== title),
              })
            }
          >
            {title}
            <Icon name={open ? "minus" : "plus"} />
          </button>
          {title === "常用" && open && pinned.length > 1 && (
            <button className="text-button" onClick={() => edit(!editing)}>
              {editing ? "完成" : "排序"}
            </button>
          )}
        </div>
        <div hidden={!open}>{children}</div>
      </section>
    );
  }
  return (
    <>
      <div className="tools-head">
        {(["动作", "收藏"] as const).map((p) => (
          <button
            className="text-button"
            key={p}
            aria-pressed={page === p}
            onClick={() => save({ toolTab: p })}
          >
            {p}
          </button>
        ))}
        <button
          className="icon-btn"
          aria-label="关闭工具"
          title="关闭"
          onClick={close}
        >
          <Icon name="close" />
        </button>
      </div>
      <div hidden={page !== "动作"}>
        {group(
          "快捷操作",
          <div className="tool-quick">
            <button className="primary" onClick={create}>
              <Icon name="plus" />
              新建笔记
            </button>
            <div ref={slot} />
            {pathname === "/captures" && cap?.inline_todos_enabled && (
              <Link onClick={close} to="/planner?view=inline">
                查看文内待办
              </Link>
            )}
            {pathname === "/planner" && cap?.reports_enabled && (
              <Link onClick={close} to="/reports?tab=task">
                查看任务报表
              </Link>
            )}
            {pathname === "/library" && (
              <Link onClick={close} to="/library?select=organize">
                批量整理
              </Link>
            )}
          </div>,
        )}
        {group(
          "常用",
          pinned.length ? (
            pinned.map(item)
          ) : (
            <p className="tools-empty">点下方入口旁的图钉，固定到这里。</p>
          ),
        )}
        {group("更多入口", more.map(item))}
      </div>
      {page === "收藏" && <FavoriteNotes reference={reference} close={close} />}
    </>
  );
}

import { availableTools } from "../lib/tools";
import { capabilities } from "../data/server";
import { createContext, useContext, useState } from "react";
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

export function WorkspaceTools({
  close,
  create,
  slot,
}: {
  close: () => void;
  create: () => void;
  slot: (node: HTMLElement | null) => void;
}) {
  const { data, notify } = useLibrary();
  const [page, setPage] = useState("动作");
  const prefs = workspace();
  const actions = prefs.actions || [];
  const tools = new Map([
    ["/planner", "计划与待办"],
    ["/knowledge", "知识与回顾"],
    ["/organize", "整理记录"],
    ["/assistant", "AI 问答"],
    ["/activity", "后台任务"],
    ["/settings/features", "功能管理"],
  ]);
  const cap = capabilities();
  for (const [path, label] of availableTools(cap))
    tools.set("/tools/" + path, label);
  if (cap?.projects_enabled) tools.set("/projects", "项目与领域");
  if (cap?.reports_enabled) tools.set("/reports", "报表与复盘");
  if (cap?.templates_enabled) tools.set("/templates", "模板");
  if (cap?.clips_enabled || cap?.views_enabled)
    tools.set("/resources", "剪藏与资料");
  if (cap?.period_enabled || cap?.capture_enabled)
    tools.set("/captures", "日记录与速记");
  function save(items: string[]) {
    try {
      remember({ actions: items });
    } catch {
      notify("无法保存本机常用入口");
    }
  }
  return (
    <>
      <div className="action-row">
        {["动作", "收藏"].map((p) => (
          <button
            className="secondary"
            key={p}
            aria-pressed={page === p}
            onClick={() => setPage(p)}
          >
            {p}
          </button>
        ))}
        <button className="text-button" onClick={close}>
          关闭工具
        </button>
      </div>
      <div hidden={page !== "动作"}>
        <div ref={slot} />
        <button className="primary" onClick={create}>
          新建笔记
        </button>
        {!!actions.length && <h3>常用</h3>}
        {actions.map(
          (path, i) =>
            tools.has(path) && (
              <div key={path} className="action-row">
                <Link to={path} id={"pin-" + i}>
                  {tools.get(path)}
                </Link>
                {[-1, 1].map((d) => (
                  <button
                    className="text-button"
                    key={d}
                    disabled={!actions[i + d]}
                    onClick={() => {
                      const sorted = actions.slice();
                      sorted.splice(i, 1);
                      sorted.splice(i + d, 0, path);
                      save(sorted);
                    }}
                  >
                    {d < 0 ? "上移" : "下移"}
                  </button>
                ))}
                <button
                  className="text-button"
                  onClick={() => save(actions.filter((x) => x !== path))}
                >
                  移除
                </button>
              </div>
            ),
        )}
        <h3>更多</h3>
        {[...tools].map(([path, title]) => (
          <div key={path} className="action-row">
            <Link to={path}>{title}</Link>
            <button
              className="text-button"
              onClick={() => {
                const i = actions.indexOf(path);
                if (i >= 0) document.getElementById("pin-" + i)?.focus();
                else save([...actions, path]);
              }}
            >
              {actions.includes(path) ? "定位常用" : "加入常用"}
            </button>
          </div>
        ))}
      </div>
      {page === "收藏" && (
        <>
          {!data!.notes.some((n) => n.favorite) && <p>还没有收藏的笔记</p>}
          {data!.notes
            .filter((n) => n.favorite)
            .map((n) => (
              <Link key={n.id} to={"/notes/" + n.id}>
                {n.title}
              </Link>
            ))}
          {prefs.recent && (
            <>
              <h3>最近打开</h3>
              {prefs.opened?.map((id) => (
                <Link key={id} to={"/notes/" + encodeURIComponent(id)}>
                  {data!.notes.find((n) => n.id === id)?.title || "核对原笔记"}
                </Link>
              ))}
            </>
          )}
        </>
      )}
    </>
  );
}

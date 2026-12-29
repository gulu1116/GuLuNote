import { useEffect, useState } from "react";
import { useLocation } from "react-router-dom";
import { useLibrary } from "../data/context";
import { api, capabilities, libraryScope } from "../data/session";
import { remember, workspace } from "../data/workspace";
import { sectionNames, type Section } from "../data/types";
import { availableTools } from "../lib/tools";
import { Icon, Modal } from "./Primitives";

type Row = [string, string, string, boolean?];

export function useSectionCounts() {
  const { data, mode, disconnected } = useLibrary();
  const generation = data?.listingGeneration;
  const scope = libraryScope();
  const [summary, setSummary] = useState<{
    key: string;
    counts: Partial<Record<Section, number>>;
  }>();
  const key = scope + "/" + generation;
  useEffect(() => {
    if (disconnected || !generation) return;
    let live = true;
    void api("/notes?section_counts=true")
      .then((r) => {
        if (live && r.counts && r.library_id + "." + r.library_epoch === scope)
          setSummary({ key, counts: r.counts });
      })
      .catch(() => {
        if (live) setSummary(undefined);
      });
    return () => {
      live = false;
    };
  }, [key, disconnected, generation, scope]);
  return (section: Section) =>
    mode === "demo"
      ? data?.notes.filter((n) => n.section === section && !n.archivedAt).length
      : !disconnected && summary?.key === key
        ? (summary.counts[section] ?? 0)
        : undefined;
}

export function Sidebar({
  nav,
  count,
}: {
  count: (s: Section) => number | undefined;
  nav: (
    text: string,
    icon: string,
    to: string,
    active: boolean,
    count?: number,
  ) => React.ReactNode;
}) {
  const { mode, notify } = useLibrary();
  const path = useLocation().pathname;
  const caps = capabilities();
  const local = workspace();
  const [customize, edit] = useState(false);
  const [draft, setDraft] = useState<string[]>([]);
  const rows: Row[] = [
    ["工作台", "home", "/home"],
    ["AI 问答", "spark", "/assistant"],
    ["计划与待办", "calendar", "/planner"],
    [
      "日记录与速记",
      "journal",
      "/captures",
      !!(caps?.capture_enabled || caps?.period_enabled),
    ],
    ["项目与领域", "layers", "/projects", !!caps?.projects_enabled],
    ["全部笔记", "book", "/library"],
    [
      caps?.clips_enabled ? "剪藏与资料" : "资料与成果",
      "archive",
      "/resources",
      mode === "api",
    ],
    ["效率工具", "timer", "/tools", availableTools(caps).length > 0],
    ["报表与复盘", "chart", "/reports", !!caps?.reports_enabled],
    ["知识与回顾", "study", "/knowledge"],
  ];
  const management: Row[] = [
    ["模板", "edit", "/templates", !!caps?.templates_enabled],
    ["整理笔记", "history", "/organize"],
    ["回收站", "trash", "/trash"],
    ["后台任务", "activity", "/activity"],
  ];
  const hidden = [
    ...(local.hiddenNav || []),
    ...(local.planner === false ? ["/planner"] : []),
    ...(local.knowledge === false ? ["/knowledge"] : []),
  ];
  const optional = [...rows, ...management].filter(
    ([, , to, on]) => on !== false && !["/home", "/library"].includes(to),
  );
  function links(items: Row[]) {
    return items.map(
      ([title, icon, to, on]) =>
        on !== false &&
        !hidden.includes(to) &&
        nav(title, icon, to, path === to || path.startsWith(to + "/")),
    );
  }
  function save() {
    try {
      remember({
        hiddenNav: draft.filter((x) => x !== "/planner" && x !== "/knowledge"),
        planner: !draft.includes("/planner"),
        knowledge: !draft.includes("/knowledge"),
      });
      edit(false);
    } catch {
      notify("本机导航偏好未保存，请检查浏览器存储");
    }
  }
  return (
    <>
      {links(rows)}
      <div className="nav-title">我的知识库</div>
      {(Object.keys(sectionNames) as Section[]).map((s) =>
        nav(
          sectionNames[s],
          s,
          s === "inbox" ? "/inbox" : "/sections/" + s + "/folders/root",
          s === "inbox"
            ? path === "/inbox"
            : path.startsWith("/sections/" + s + "/"),
          count(s),
        ),
      )}
      {management.some(
        ([, , to, on]) => on !== false && !hidden.includes(to),
      ) && <div className="nav-title">管理</div>}
      {links(management)}
      <button
        className="nav edit-nav"
        onClick={() => {
          setDraft(hidden);
          edit(true);
        }}
      >
        <Icon name="sliders" />
        <span>自定义导航</span>
      </button>
      {customize && (
        <Modal
          title="自定义导航"
          onClose={() => edit(false)}
          footer={
            <>
              <button className="text-button" onClick={() => setDraft([])}>
                全部显示
              </button>
              <button className="secondary" onClick={() => edit(false)}>
                取消
              </button>
              <button className="primary" onClick={save}>
                保存
              </button>
            </>
          }
        >
          <p className="nav-caption">
            选择本机导航中显示的入口。隐藏后仍可从工具打开，已有内容会保留。
          </p>
          <div className="nav-options">
            {optional.map(([label, icon, to]) => (
              <label key={to}>
                <Icon name={icon} />
                <span>{label}</span>
                <input
                  type="checkbox"
                  checked={!draft.includes(to)}
                  onChange={(e) =>
                    setDraft(
                      e.target.checked
                        ? draft.filter((x) => x !== to)
                        : [...draft, to],
                    )
                  }
                />
              </label>
            ))}
          </div>
        </Modal>
      )}
    </>
  );
}

import { useEffect, useMemo, useState, useRef } from "react";
import {
  Link,
  useLocation,
  useNavigate,
  useSearchParams,
} from "react-router-dom";
import { useLibrary } from "../data/context";
import { api, capabilities } from "../data/session";
import { writeRecoverable } from "../data/requests";
import { expected } from "../captures/client";
import { Icon, Modal, PageHead } from "../components/Primitives";
import { Detail } from "../projects/Detail";
import { TaskDetail } from "../projects/TaskDetail";
import {
  open,
  states,
  projectTasks,
  summary,
  type Board,
  type Project,
  type Task,
  type Run,
} from "../projects/model";
import "../styles/projects.css";

const errors: Record<string, string> = {
  REVISION_CONFLICT: "清单已变更，请刷新后核对再提交。",
  PROMOTION_CHANGED: "升级后有新工作，请选择保留项目。",
  NAME_CONFLICT: "已有同名领域，请更改名称。",
  DATE_CONFLICT: "结束日期不能早于开始日期。",
  OPEN_MEMBERS: "还有未完成事项，请先处理。",
  OPEN_CHILDREN: "请先完成或解除未结束的子任务。",
  CYCLE: "不能建立循环关系。",
  HAS_PARENT: "该任务已有父任务。",
  BLOCKED_TASK: "请在任务详情检查前置事项，并说明继续原因。",
  CONVERSION_FAILED: "字段中有不能转换的值，原值已保留。",
  FEATURE_DISABLED: "项目已停用，输入仍保留。",
  AUTHORIZATION_CHANGED: "权限已变化，请重新核对。",
  CLOSED_PROJECT: "请先重开项目。",
};

export default function Projects() {
  const { pathname } = useLocation();
  return <Workspace key={pathname} path={pathname} />;
}
function Workspace({ path }: { path: string }) {
  const { mode, reload } = useLibrary(),
    go = useNavigate(),
    [params, set] = useSearchParams();
  const [, , second, last] = path.split("/");
  const area = second === "areas",
    task = second === "tasks";
  const id = area || task ? last : second;
  const [board, show] = useState<Board>(),
    [error, fail] = useState(""),
    [form, edit] = useState(""),
    [busy, lock] = useState(false),
    [query, search] = useState(""),
    [finding, find] = useState(false);
  const posting = useRef(false);
  const tasks = useMemo(
    () => (board && !area && !task && !id ? projectTasks(board) : undefined),
    [board, area, task, id],
  );
  const load = () =>
    api<Board>("/projects" + (task ? "?task_id=" + encodeURIComponent(id) : ""))
      .then((data) => {
        show(data);
        fail("");
      })
      .catch(() => fail("项目暂时不可用，请刷新后重试。"));
  useEffect(() => {
    if (mode === "api") void load();
  }, []);
  if (mode !== "api") return <p>请连接笔记库使用项目。</p>;
  const run: Run = async (cmd, done) => {
    if (!board || posting.current) return;
    posting.current = true;
    lock(true);
    fail("");
    try {
      const result = await writeRecoverable(
        "/projects",
        { ...expected(board.proof), ...cmd },
        "projects",
      );
      await load();
      void reload();
      done?.(result);
    } catch (e) {
      fail(
        errors[(e as { code: string }).code] ||
          "操作未完成，请检查输入。网络异常时可重试原操作。",
      );
    } finally {
      posting.current = false;
      lock(false);
    }
  };
  const alert = error && (
    <p role="alert">
      {error}{" "}
      <button type="button" className="text-button" onClick={() => void load()}>
        刷新
      </button>
    </p>
  );
  if (!board)
    return (
      <section className="content-panel pj">{alert || "正在读取…"}</section>
    );
  const b = board,
    list = area ? b.areas : b.projects,
    p = list.find((x) => x.id === id);
  const views = area
    ? { open: "使用中", closed: "已归档" }
    : {
        open: "未结项",
        today: "今日",
        plan: "规划",
        month: "月历",
        closed: "已结项",
      };
  const selected = params.get("view") || "open";
  const view = Object.hasOwn(views, selected) ? selected : "open",
    month = params.get("month") || b.today.slice(0, 7);
  const needle = query.trim().toLocaleLowerCase();
  const visible = (task || id ? [] : list)
    .filter((x) => {
      if (needle && !x.title.toLocaleLowerCase().includes(needle)) return false;
      if (view === "closed") return !open(x);
      if (!open(x)) return false;
      const start = x.start_date || x.end_date || "",
        end = x.end_date || x.start_date || "";
      if (view === "today")
        return (
          x.status !== "Paused" && !!start && start <= b.today && end >= b.today
        );
      if (view === "month")
        return start.slice(0, 7) <= month && end.slice(0, 7) >= month;
      if (view === "plan") return start.startsWith(month);
      return true;
    })
    .sort((x, y) =>
      view === "plan" || view === "month"
        ? (x.start_date || x.end_date || "").localeCompare(
            y.start_date || y.end_date || "",
          )
        : y.revision - x.revision,
    );
  const current = form === "edit" ? p : undefined;
  const editingArea = area && form !== "project";
  const parents = (form && !editingArea ? b.projects : []).filter(
    (x) => x.id !== current?.id && (open(x) || x.id === current?.parent_id),
  );
  const canBindCard = !current && b.cards.length > 0;
  return (
    <section className="content-panel pj" aria-busy={busy}>
      {!form && alert}
      {!b.enabled && !task && (
        <p className="pj-banner">
          项目与领域已停用，历史内容仅供查阅。
          <Link to="/settings/features">功能设置</Link>
        </p>
      )}
      {task ? (
        <TaskDetail b={b} run={run} />
      ) : p ? (
        <Detail
          p={p}
          b={b}
          area={area}
          run={run}
          edit={() => edit("edit")}
          create={() => edit("project")}
        />
      ) : id ? (
        <Link to="/projects">项目不存在，返回清单</Link>
      ) : (
        <>
          <PageHead
            kicker=""
            title="项目与领域"
            action={
              b.enabled && (
                <div className="pj-list-actions">
                  {!area && capabilities()?.templates_enabled && (
                    <Link
                      to="/templates"
                      title="使用模板"
                      aria-label="使用模板"
                    >
                      <Icon name="layers" />
                      <span>使用模板</span>
                    </Link>
                  )}
                  <button className="primary" onClick={() => edit("new")}>
                    <Icon name="plus" />
                    新建{area ? "领域" : "项目"}
                  </button>
                </div>
              )
            }
          />
          <div className="pj-list-tools">
            <nav className="pj-list-tabs" aria-label="切换项目与领域">
              <Link aria-current={!area ? "page" : undefined} to="/projects">
                项目{!area && <small>{visible.length}</small>}
              </Link>
              <Link
                aria-current={area ? "page" : undefined}
                to="/projects/areas"
              >
                领域{area && <small>{visible.length}</small>}
              </Link>
            </nav>
            <select
              aria-label={area ? "领域视图" : "项目视图"}
              value={view}
              onChange={(e) => {
                const view = e.currentTarget.value;
                set(
                  view === "open"
                    ? {}
                    : ["plan", "month"].includes(view)
                      ? { view, month }
                      : { view },
                );
              }}
            >
              {Object.entries(views).map(([key, label]) => (
                <option value={key} key={key}>
                  {label}
                </option>
              ))}
            </select>
            <button
              className="icon-btn"
              title={finding ? "清除查找" : "查找"}
              aria-label={finding ? "清除查找" : area ? "查找领域" : "查找项目"}
              aria-expanded={finding}
              onClick={() => {
                search("");
                find(!finding);
              }}
            >
              <Icon name={finding ? "close" : "search"} />
            </button>
          </div>
          {(finding || ["month", "plan"].includes(view)) && (
            <div className="pj-row pj-find">
              {["month", "plan"].includes(view) && (
                <input
                  aria-label="选择月份"
                  type="month"
                  value={month}
                  onChange={(e) => set({ view, month: e.target.value })}
                />
              )}
              {finding && (
                <input
                  autoFocus
                  type="search"
                  aria-label={area ? "查找领域" : "查找项目"}
                  value={query}
                  placeholder={area ? "查找领域" : "查找项目"}
                  onKeyDown={(e) => {
                    if (e.key === "Escape") {
                      search("");
                      find(false);
                    }
                  }}
                  onChange={(e) => search(e.target.value)}
                />
              )}
            </div>
          )}
          {!visible.length && (
            <div className="pj-empty">
              {query
                ? "没有匹配结果"
                : view === "open" && b.enabled
                  ? area
                    ? "为长期关注的方向建立一个领域。"
                    : "新建项目，写下想达成的结果和第一步。"
                  : "暂无内容"}
            </div>
          )}
          {visible.map((x) => (
            <Summary key={x.id} tasks={tasks?.get(x.id)} p={x} area={area} />
          ))}
        </>
      )}
      {form && (
        <Modal
          title={(current ? "编辑" : "新建") + (editingArea ? "领域" : "项目")}
          confirmDiscard
          onClose={() => {
            if (!busy) edit("");
          }}
          footer={
            <>
              <button
                type="button"
                className="secondary"
                disabled={busy}
                onClick={() => edit("")}
              >
                取消
              </button>
              <button
                type="submit"
                form="project-editor"
                className="primary"
                disabled={busy}
              >
                {current ? "保存" : "创建"}
              </button>
            </>
          }
        >
          <form
            id="project-editor"
            className="pj-form"
            onSubmit={(e) => {
              e.preventDefault();
              const data = Object.fromEntries(new FormData(e.currentTarget));
              run(
                {
                  action: current ? "edit" : "create",
                  owner_type: editingArea ? "area" : "project",
                  id: current?.id,
                  ...data,
                  start_date: data.start_date || null,
                  end_date: data.end_date || null,
                  parent_id: data.parent_id || null,
                  area_id: form === "project" ? p?.id : null,
                  card_id: data.card_id || null,
                },
                (r) => {
                  edit("");
                  go((editingArea ? "/projects/areas/" : "/projects/") + r.id);
                },
              );
            }}
          >
            <label>
              名称
              <input
                autoFocus
                required
                maxLength={512}
                name="title"
                placeholder={
                  current
                    ? undefined
                    : editingArea
                      ? "为领域命名"
                      : "为项目命名，回车创建"
                }
                defaultValue={current?.title}
              />
            </label>
            <label>
              {editingArea ? "长期关注方向" : "期望成果"}
              <textarea
                name="description"
                rows={3}
                defaultValue={current?.description}
              />
            </label>
            <label>
              下一步
              <input
                name="next_step"
                maxLength={512}
                defaultValue={current?.next_step}
              />
            </label>
            <div className="pj-row">
              {!editingArea && (
                <label>
                  开始日期
                  <input
                    type="date"
                    name="start_date"
                    defaultValue={current?.start_date}
                  />
                </label>
              )}
              <label>
                {editingArea ? "复核日期" : "目标日期"}
                <input
                  type="date"
                  name="end_date"
                  defaultValue={current?.end_date}
                />
              </label>
            </div>
            {!editingArea && (parents.length > 0 || canBindCard) && (
              <details open={!!current?.parent_id}>
                <summary>
                  {[parents.length > 0 && "父项目", canBindCard && "接续卡"]
                    .filter(Boolean)
                    .join("与")}
                </summary>
                {parents.length > 0 && (
                  <label>
                    父项目
                    <select
                      name="parent_id"
                      defaultValue={current?.parent_id || ""}
                    >
                      <option value="">无</option>
                      {parents.map((x) => (
                        <option key={x.id} value={x.id}>
                          {x.title}
                        </option>
                      ))}
                    </select>
                  </label>
                )}
                {canBindCard && (
                  <label>
                    绑定接续卡
                    <select name="card_id">
                      <option value="">无</option>
                      {b.cards.map((x) => (
                        <option key={x.id} value={x.id}>
                          {x.title} · {x.id.slice(0, 5)}
                        </option>
                      ))}
                    </select>
                  </label>
                )}
              </details>
            )}
            {alert}
          </form>
        </Modal>
      )}
    </section>
  );
}
function Summary({
  tasks,
  p,
  area,
}: {
  tasks?: Task[];
  p: Project;
  area: boolean;
}) {
  const count = tasks && summary(tasks);
  return (
    <Link
      className="pj-item pj-summary"
      to={(area ? "/projects/areas/" : "/projects/") + p.id}
    >
      <div className="pj-grow">
        <strong title={p.title}>{p.title}</strong>
        {(p.next_step || p.description) && (
          <small>{p.next_step || p.description}</small>
        )}
        {(p.start_date || p.end_date) && (
          <small>
            {p.start_date && p.end_date
              ? p.start_date + " — " + p.end_date
              : area
                ? "复核 " + p.end_date
                : p.start_date
                  ? "开始 " + p.start_date
                  : "目标 " + p.end_date}
          </small>
        )}
      </div>
      {count && (
        <div className="pj-progress">
          <progress
            aria-label="行动进度"
            value={count.done}
            max={count.all.length}
          />
          <small>{count.label}</small>
        </div>
      )}
      {!area && (
        <span className="pj-state" data-status={p.status}>
          {states[p.status]}
        </span>
      )}
      <Icon name="chevron-right" />
    </Link>
  );
}

import { preventComposingEnter } from "../lib/keyboard";
import { useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { AnchoredMenu, Icon, Modal } from "../components/Primitives";
import { ask as askConfirm, discard } from "../lib/confirm";
import { capabilities } from "../data/session";
import { exportServer } from "../data/exports";
import {
  active,
  open,
  matches,
  labels,
  states,
  progress,
  href,
  type Item,
  type Project,
  type Task,
  type Board,
  type Kind,
  type Run,
} from "./model";

function ProjectExport({ id }: { id: string }) {
  const [open, setOpen] = useState(false),
    [assets, include] = useState(false),
    [busy, lock] = useState(false),
    [error, fail] = useState("");
  return (
    <>
      <button
        className="text-button"
        disabled={busy}
        onClick={() => setOpen(true)}
      >
        {busy ? "导出中…" : "导出项目"}
      </button>
      {open && (
        <Modal title="导出项目" onClose={() => setOpen(false)}>
          <p>
            包含项目说明、直属任务和成员笔记。引用、子项目、成果和提醒不随包导出。
          </p>
          <label>
            <input
              type="checkbox"
              checked={assets}
              onChange={(e) => include(e.target.checked)}
            />{" "}
            包含成员笔记附件
          </label>
          {error && <p role="alert">{error}</p>}
          <div className="action-row">
            <button
              className="primary"
              disabled={busy}
              onClick={async () => {
                lock(true);
                fail("");
                try {
                  await exportServer("project_zip", id, assets);
                  setOpen(false);
                } catch (e) {
                  fail((e as Error).message);
                } finally {
                  lock(false);
                }
              }}
            >
              {busy ? "正在打包…" : "下载 ZIP"}
            </button>
          </div>
        </Modal>
      )}
    </>
  );
}

function Attributes({
  b,
  run,
  id,
  kind,
}: {
  b: Board;
  run: Run;
  id: string;
  kind: string;
}) {
  const values = new Map<string, Board["values"][number]>();
  for (const row of b.values)
    if (row.target_id === id) values.set(row.field_id, row);
  return (
    <details>
      <summary>自定义属性</summary>
      {b.fields
        .filter((f) => f.kind === kind)
        .map((f) => {
          const v = values.get(f.id);
          return (
            <form
              key={f.id + f.type}
              className="pj-row"
              onSubmit={(e) => {
                e.preventDefault();
                const raw = new FormData(e.currentTarget).get(
                  "value",
                ) as string;
                run({
                  action: "value",
                  kind,
                  id: f.id,
                  target_id: id,
                  value:
                    raw === ""
                      ? null
                      : f.type === "boolean"
                        ? raw === "true"
                        : f.type === "number"
                          ? Number(raw)
                          : raw,
                });
              }}
            >
              <label>
                {f.title}
                {f.type === "boolean" ? (
                  <select name="value" defaultValue={String(v?.value ?? "")}>
                    <option value="">空</option>
                    <option value="false">否</option>
                    <option value="true">是</option>
                  </select>
                ) : (
                  <input
                    name="value"
                    defaultValue={String(v?.value ?? "")}
                    type={f.type}
                    step="any"
                  />
                )}
              </label>
              <button className="secondary">保存</button>
              {f.type === "text" && (
                <button
                  type="button"
                  className="text-button"
                  onClick={async () => {
                    if (
                      await askConfirm({
                        title: "改为数字",
                        message:
                          "将该字段的所有值转换为数字？无法转换时会保留原值。",
                        confirm: "改为数字",
                      })
                    )
                      run({
                        action: "field",
                        kind,
                        id: f.id,
                        field_type: "number",
                        title: f.title,
                      });
                  }}
                >
                  改为数字
                </button>
              )}
            </form>
          );
        })}
      <form
        className="pj-row"
        onSubmit={(e) => {
          e.preventDefault();
          const form = e.currentTarget;
          run(
            {
              action: "field",
              kind,
              ...Object.fromEntries(new FormData(form)),
            },
            () => form.reset(),
          );
        }}
      >
        <input required name="title" placeholder="字段名称" />
        <select name="field_type" aria-label="字段类型">
          <option value="text">文字</option>
          <option value="number">数字</option>
          <option value="boolean">是 / 否</option>
        </select>
        <button className="secondary">添加字段</button>
      </form>
    </details>
  );
}
export function Detail({
  b,
  p,
  area,
  run,
  edit,
  create,
}: {
  b: Board;
  p: Project;
  area: boolean;
  run: Run;
  edit: () => void;
  create: () => void;
}) {
  const [params, set] = useSearchParams(),
    go = useNavigate();
  const [target, pick] = useState(""),
    [query, search] = useState(""),
    [all, rollup] = useState(false);
  const entry = useRef<HTMLInputElement>(null);
  const [archive, ask] = useState(params.has("finish"));
  const [menu, setMenu] = useState<HTMLButtonElement>();
  const own = area ? "area" : "project",
    id = p.id;
  const options: Record<string, Item[]> = {
    project: b.projects,
    note: b.notes,
    clip: b.clips,
    delivery: b.deliveries,
    card: b.cards,
  };
  const tabs = [
    ...(area ? ["project"] : []),
    "task",
    "note",
    ...(capabilities()?.clips_enabled ? ["clip"] : []),
    ...(area ? [] : ["milestone", "delivery", "card"]),
  ] as Kind[];
  const tab: string = tabs.find((k) => k === params.get("tab")) || tabs[0],
    kind = tab as Kind;
  const data = matches(b, id, kind);
  const items =
    kind === "task" ? b.tasks.filter(active) : (options[kind] ?? []);
  const needle = query.trim().toLocaleLowerCase();
  const selected = items.filter(
    (x) =>
      data.has(x.id) &&
      (!needle || x.title.toLocaleLowerCase().includes(needle)),
  );
  const can = b.enabled && open(p);
  const available = can ? items.filter((x) => !data.get(x.id)?.direct) : [];
  const summary = area ? null : progress(b, id, all);
  const children = b.projects.filter((c) => c.parent_id === id);
  const outstanding = archive &&
    can &&
    summary && [
      ...(all ? progress(b, id) : summary).all.filter(
        (t) => t.status !== "Done",
      ),
      ...(p.milestones ?? []).filter((m) => !m.done),
      ...children.filter(open),
    ];
  const status = (status: string) =>
    run({ id, owner_type: own, action: "status", status }, () => ask(false));
  const link = { id, owner_type: own, action: "link", kind };
  const origin = p.origin;
  return (
    <>
      <div className="pj-row pj-head">
        <Link to={area ? "/projects/areas" : "/projects"}>
          ‹ {area ? "全部领域" : "全部项目"}
        </Link>
        <span className="pj-grow" />
        <span className="pj-state">{states[p.status]}</span>
        {can && (
          <button className="secondary" onClick={edit}>
            编辑
          </button>
        )}
        {b.enabled && (
          <button
            className="icon-btn"
            aria-label={area ? "更多领域操作" : "更多项目操作"}
            aria-expanded={!!menu}
            aria-haspopup="menu"
            onClick={(e) => setMenu(menu ? undefined : e.currentTarget)}
          >
            <Icon name="more" />
          </button>
        )}
        {menu && b.enabled && (
          <AnchoredMenu
            label={area ? "更多领域操作" : "更多项目操作"}
            anchor={menu}
            onClose={() => setMenu(undefined)}
          >
            {area ? (
              <button
                role="menuitem"
                onClick={() => status(open(p) ? "Archived" : "Doing")}
              >
                {open(p) ? "归档" : "恢复"}
              </button>
            ) : (
              <>
                {can && (
                  <button
                    role="menuitem"
                    onClick={() =>
                      status(p.status === "Paused" ? "Doing" : "Paused")
                    }
                  >
                    {p.status === "Paused" ? "继续" : "暂停"}
                  </button>
                )}
                <button
                  role="menuitem"
                  onClick={() => (can ? ask(true) : status("Doing"))}
                >
                  {can ? "结项" : "重开项目"}
                </button>
                {can && capabilities()?.reminders_enabled && (
                  <button
                    role="menuitem"
                    onClick={() => go("/planner?remindProject=" + id)}
                  >
                    提醒
                  </button>
                )}
              </>
            )}
          </AnchoredMenu>
        )}
      </div>
      <h1>{p.title}</h1>
      <div className="pj-row pj-meta">
        {p.start_date && <small>开始 {p.start_date}</small>}
        {p.end_date && (
          <small>
            {area ? "复核" : "目标"} {p.end_date}
          </small>
        )}
        {summary && (
          <>
            {summary.all.length > 0 && (
              <>
                <strong>{summary.label}</strong>
                <progress
                  aria-label="行动进度"
                  value={summary.done}
                  max={summary.all.length}
                />
              </>
            )}
            {children.length > 0 && (
              <label>
                <input
                  type="checkbox"
                  checked={all}
                  onChange={(e) => rollup(e.target.checked)}
                />{" "}
                含子项目
              </label>
            )}
            <Link
              to={"/assistant?project=" + encodeURIComponent(id)}
              onClick={async (e) => {
                if (!entry.current?.value.trim()) return;
                e.preventDefault();
                if (await discard("放弃尚未添加的内容，进入问答？", "放弃输入"))
                  go("/assistant?project=" + encodeURIComponent(id));
              }}
            >
              项目问答
            </Link>
            {b.enabled && <ProjectExport id={id} />}
            {can && capabilities()?.focus_enabled && (
              <Link to={"/tools/focus?project=" + id}>开始专注</Link>
            )}
          </>
        )}
      </div>
      {p.description && <p className="pj-copy">{p.description}</p>}
      {p.next_step && <p>下一步 · {p.next_step}</p>}
      {children.map((c) => (
        <Link key={c.id} className="pj-item" to={href("project", c.id)}>
          子项目 · {c.title}
        </Link>
      ))}
      {origin && (
        <div className="pj-row">
          <Link to={href("task", origin.task_id)}>查看升级前任务</Link>
          {can && (
            <>
              <button
                className="text-button"
                onClick={async () => {
                  if (
                    await askConfirm({
                      title: "撤销升级",
                      message:
                        "恢复原任务并移除这个项目。项目有后续修改时会阻止撤销。",
                      confirm: "撤销升级",
                      danger: true,
                    })
                  )
                    run({ action: "undo", id }, () =>
                      go(href("task", origin.task_id)),
                    );
                }}
              >
                撤销升级
              </button>
              <button
                className="text-button"
                onClick={async () => {
                  if (
                    await askConfirm({
                      title: "恢复原任务",
                      message: "恢复原任务，同时保留本项目及之后的工作。",
                      confirm: "恢复原任务",
                    })
                  )
                    run({ action: "undo", id, keep: true });
                }}
              >
                恢复原任务并保留项目
              </button>
            </>
          )}
        </div>
      )}
      {outstanding && (
        <section className="pj-banner">
          {outstanding.length ? (
            <>
              <h3>请先处理以下行动、子项目或里程碑</h3>
              {outstanding.map((x) => (
                <p key={x.id}>{x.title}</p>
              ))}
            </>
          ) : (
            <>
              <h3>已无未结事项，确认完成项目？</h3>
              <button className="primary" onClick={() => status("Done")}>
                确认完成
              </button>
            </>
          )}
          <button className="text-button" onClick={() => ask(false)}>
            返回
          </button>{" "}
          <button
            className="text-button"
            onClick={async () => {
              if (
                await askConfirm({
                  title: "取消项目",
                  message: "项目会标记为已取消，全部任务、资料与成果都会保留。",
                  confirm: "取消项目",
                  cancel: "返回",
                  danger: true,
                })
              )
                status("Cancelled");
            }}
          >
            取消项目
          </button>
        </section>
      )}
      <nav className="pj-tabs" aria-label="关联内容">
        {tabs.map((k) => (
          <button
            key={k}
            aria-pressed={tab === k}
            onClick={async () => {
              if (
                tab === k ||
                (entry.current?.value.trim() &&
                  !(await discard(
                    "放弃尚未添加的内容，切换标签？",
                    "放弃输入",
                  )))
              )
                return;
              set({ tab: k }, { replace: true });
              pick("");
              search("");
            }}
          >
            {labels[k] || "里程碑"}
          </button>
        ))}
      </nav>
      {can && (
        <div key={tab}>
          {tab === "project" && (
            <button className="primary" onClick={create}>
              新建项目
            </button>
          )}
          {["task", "note", "milestone"].includes(tab) && (
            <form
              className="pj-row pj-add"
              onSubmit={(e) => {
                e.preventDefault();
                const form = e.currentTarget,
                  values = new FormData(form);
                if (!entry.current?.value.trim()) {
                  entry.current?.focus();
                  return;
                }
                run(
                  tab === "milestone"
                    ? {
                        action: "milestone",
                        id,
                        title: values.get("title"),
                        end_date: values.get("end_date") || null,
                      }
                    : { ...link, title: values.get("title") },
                  (r) => {
                    if (!form.isConnected) return;
                    const current = new FormData(form);
                    if (
                      current.get("title") !== values.get("title") ||
                      current.get("end_date") !== values.get("end_date")
                    )
                      return;
                    form.reset();
                    if (tab === "note" && r.target_id)
                      go(href("note", r.target_id));
                    else if (
                      document.activeElement === document.body ||
                      form.contains(document.activeElement)
                    )
                      entry.current?.focus();
                  },
                );
              }}
            >
              <input
                ref={entry}
                name="title"
                aria-label={"新建" + (labels[kind] || "里程碑")}
                autoComplete="off"
                onKeyDown={preventComposingEnter}
                className="pj-grow"
                placeholder={
                  "新建" + (labels[kind] || "里程碑") + "，按回车添加"
                }
                required
                maxLength={512}
              />
              {tab === "milestone" && (
                <input type="date" name="end_date" aria-label="里程碑日期" />
              )}
              <button className="primary">添加</button>
            </form>
          )}
          {tab !== "milestone" && available.length > 0 && (
            <details
              className="pj-linker"
              open={!["task", "note"].includes(tab)}
            >
              <summary>关联已有{labels[kind]}</summary>
              <div className="pj-row">
                <select
                  value={target}
                  onChange={(e) => pick(e.target.value)}
                  aria-label="关联已有"
                >
                  <option value="">选已有{labels[kind]}</option>
                  {available.map((x) => (
                    <option key={x.id} value={x.id}>
                      {x.title} · {x.id.slice(0, 5)}
                    </option>
                  ))}
                </select>
                <button
                  disabled={!target}
                  className="secondary"
                  onClick={async () => {
                    const prev =
                      tab === "task" &&
                      !area &&
                      b.links.find(
                        (l) =>
                          l.owner_type === "project" &&
                          l.kind === "task" &&
                          l.target_id === target &&
                          l.role === "member",
                      );
                    if (
                      prev &&
                      !(await askConfirm({
                        title: "移交主任务",
                        message:
                          "从「" +
                          b.projects.find((x) => x.id === prev.owner_id)
                            ?.title +
                          "」移交主任务？子任务仍留在原项目。",
                        confirm: "移交任务",
                      }))
                    )
                      return;
                    run({ ...link, target_id: target, transfer: !!prev }, () =>
                      pick(""),
                    );
                  }}
                >
                  关联
                </button>
                {!area && kind === "task" && (
                  <button
                    className="text-button"
                    disabled={!target}
                    onClick={() =>
                      run(
                        { ...link, target_id: target, role: "reference" },
                        () => pick(""),
                      )
                    }
                  >
                    仅引用
                  </button>
                )}
              </div>
            </details>
          )}
        </div>
      )}
      {tab === "milestone" ? (
        p.milestones.map((m) => (
          <label className="pj-row pj-item" key={m.id}>
            <input
              type="checkbox"
              disabled={!can}
              checked={m.done}
              onChange={() => run({ action: "milestone", id, target_id: m.id })}
            />
            {m.title} {m.date}
          </label>
        ))
      ) : (
        <>
          {(data.size > 8 || query) && (
            <input
              placeholder="搜索关联内容"
              value={query}
              onChange={(e) => search(e.target.value)}
            />
          )}
          {!selected.length && (
            <p className="pj-empty">
              {query ? "未找到匹配的内容" : "暂无" + labels[kind]}
            </p>
          )}
          {selected.map((x) => {
            const hit = data.get(x.id)!,
              t = kind === "task" ? (x as Task) : null;
            return (
              <div className="pj-row pj-item" key={x.id}>
                {t && (
                  <input
                    type="checkbox"
                    aria-label={"完成 " + t.title}
                    checked={t.status === "Done"}
                    disabled={!can}
                    onChange={() => run({ action: "complete", id: x.id })}
                  />
                )}
                <Link
                  className={
                    "pj-grow" + (t?.status === "Done" ? " pj-done" : "")
                  }
                  to={href(kind, x.id)}
                  title={x.title}
                  state={t ? { project: id, area } : undefined}
                >
                  {x.title}
                </Link>
                {(hit.reasons.length !== 1 ||
                  hit.reasons[0] !== "直接关联") && (
                  <small>{hit.reasons.join(" · ")}</small>
                )}
                {can && hit.direct && (
                  <button
                    className="text-button"
                    onClick={() =>
                      run({ ...link, target_id: x.id, remove: true })
                    }
                  >
                    解除
                  </button>
                )}
              </div>
            );
          })}
        </>
      )}
      {can && <Attributes b={b} run={run} kind={own} id={id} />}
    </>
  );
}

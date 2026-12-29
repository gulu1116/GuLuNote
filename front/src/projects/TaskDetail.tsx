import { discard } from "../lib/confirm";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { useState } from "react";
import { active, href, type Board, type Run } from "./model";
export function TaskDetail({ b, run }: { b: Board; run: Run }) {
  const go = useNavigate(),
    t = b.task!;
  const source = useLocation().state;
  const parent = (source?.area ? b.areas : b.projects).find(
    (p) => p.id === source?.project,
  );
  const [selected, set] = useState<Record<string, string>>({});
  const [reason, explain] = useState("");
  const [choices, choose] = useState<Record<string, string>>({});
  const [title, rename] = useState("");
  const dest = t.promoted_project_id;
  const notes = new Set(t.note_ids);
  const linked = b.notes.filter((n) => notes.has(n.id));
  const childIds = new Set<string>();
  const dependencies = new Set<string>();
  for (const r of b.relations) {
    if (r.kind === "parent" && r.target_id === t.id) childIds.add(r.task_id);
    if (r.kind === "wait" && r.task_id === t.id) dependencies.add(r.target_id);
  }
  const children = b.tasks.filter((x) => childIds.has(x.id) && active(x));
  const waiting = b.tasks.filter((x) => dependencies.has(x.id));
  const blocked = waiting.some((x) => x.status !== "Done");
  return (
    <>
      <div className="pj-row">
        {parent && (
          <Link
            to={
              (source.area ? "/projects/areas/" : "/projects/") +
              parent.id +
              "?tab=task"
            }
          >
            ‹ {parent.title}
          </Link>
        )}
        <Link to={"/planner?task=" + t.id}>
          {parent ? "编辑任务" : "返回计划"}
        </Link>
        <Link
          to={"/assistant?task=" + encodeURIComponent(t.id)}
          onClick={async (e) => {
            if (!title.trim() && !reason.trim()) return;
            e.preventDefault();
            if (await discard("放弃尚未保存的更改，进入问答？"))
              go("/assistant?task=" + encodeURIComponent(t.id));
          }}
        >
          任务问答
        </Link>
        {dest && <Link to={href("project", dest)}>已转项目 · 打开项目</Link>}
      </div>
      <h1>{t.title}</h1>
      {t.description && <p className="pj-copy">{t.description}</p>}
      <div className="pj-row">
        {linked.map((n) => (
          <Link key={n.id} to={href("note", n.id)}>
            {n.title}
          </Link>
        ))}
      </div>
      {!dest && active(t) && (
        <>
          {(["parent", "wait"] as const).map((kind) => {
            const list = kind === "parent" ? children : waiting;
            const ids = kind === "parent" ? childIds : dependencies;
            const label = kind === "parent" ? "子任务" : "等待完成";
            const pick = selected[kind] || "";
            return (
              <section key={kind}>
                <h3>
                  {label} · {list.filter((x) => x.status === "Done").length} /{" "}
                  {list.length}
                </h3>
                {list.map((x) => (
                  <div key={x.id} className="pj-row pj-item">
                    <Link className="pj-grow" to={href("task", x.id)}>
                      {x.title}
                    </Link>
                    <small>
                      {active(x)
                        ? x.status === "Done"
                          ? "已完成"
                          : "进行中"
                        : "需重新确认"}
                    </small>
                    <button
                      className="text-button"
                      onClick={() =>
                        run({
                          action: "relation",
                          id: t.id,
                          target_id: x.id,
                          relation: kind,
                          remove: true,
                        })
                      }
                    >
                      解除
                    </button>
                  </div>
                ))}
                <form
                  className="pj-row"
                  onSubmit={(e) => {
                    e.preventDefault();
                    run(
                      {
                        action: "relation",
                        id: t.id,
                        relation: kind,
                        ...(pick ? { target_id: pick } : { title }),
                      },
                      () => {
                        set({ ...selected, [kind]: "" });
                        if (kind === "parent" && !pick)
                          rename((current) =>
                            current === title ? "" : current,
                          );
                      },
                    );
                  }}
                >
                  <select
                    aria-label={"选择" + label}
                    value={pick}
                    onChange={(e) =>
                      set({ ...selected, [kind]: e.target.value })
                    }
                    required={kind === "wait"}
                  >
                    <option value="">
                      {kind === "parent" ? "新建子任务" : "选择前置任务"}
                    </option>
                    {b.tasks
                      .filter(
                        (x) => active(x) && x.id !== t.id && !ids.has(x.id),
                      )
                      .map((x) => (
                        <option key={x.id} value={x.id}>
                          {x.title}
                        </option>
                      ))}
                  </select>
                  {kind === "parent" && !pick && (
                    <input
                      required
                      value={title}
                      onChange={(e) => rename(e.target.value)}
                      placeholder="子任务名称"
                    />
                  )}
                  <button className="secondary">添加</button>
                </form>
              </section>
            );
          })}
          <div className="pj-row">
            {blocked && t.status !== "Done" && (
              <input
                placeholder="仍要完成？请说明原因"
                value={reason}
                onChange={(e) => explain(e.target.value)}
              />
            )}
            <button
              className="primary"
              onClick={() => run({ action: "complete", id: t.id, reason })}
            >
              {t.status === "Done" ? "重开任务" : "完成任务"}
            </button>
          </div>
          {b.enabled && t.status !== "Done" && (
            <details>
              <summary>改为项目</summary>
              <p>
                保留原任务、排期和关联笔记作为依据。原任务退出计划，不记为完成。新项目可单独排期。
              </p>
              {children
                .filter((x) => x.status !== "Done")
                .map((x) => (
                  <label key={x.id}>
                    {x.title}
                    <select
                      value={choices[x.id] || "move"}
                      onChange={(e) =>
                        choose({ ...choices, [x.id]: e.target.value })
                      }
                    >
                      <option value="move">移入新项目</option>
                      <option value="detach">仅解除父子关系</option>
                    </select>
                  </label>
                ))}
              <button
                className="primary"
                onClick={() =>
                  run(
                    {
                      action: "upgrade",
                      id: t.id,
                      child_actions: Object.fromEntries(
                        children
                          .filter((x) => x.status !== "Done")
                          .map((x) => [x.id, choices[x.id] || "move"]),
                      ),
                    },
                    (r) => go(href("project", r.id)),
                  )
                }
              >
                确认改为项目
              </button>
            </details>
          )}
        </>
      )}
    </>
  );
}

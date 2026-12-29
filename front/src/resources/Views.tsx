import { useState, useEffect, type FormEvent } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { api, write } from "../data/session";
import { useLibrary } from "../data/context";
import { readTask } from "../data/tasks";
import { expected } from "../captures/client";
import { ask, askText } from "../lib/confirm";
import { Empty, Icon } from "../components/Primitives";
import {
  type Controls,
  type Filter,
  type Entry,
  type Kind,
  scope,
  href,
  kinds,
  noteHistory,
  historyKey,
} from "./model";
import { Options, Star } from "./Common";

const labels: Record<string, string> = {
  Doing: "进行中",
  Todo: "待处理",
  Done: "已完成",
  Paused: "暂停",
  Cancelled: "已取消",
  Archived: "已归档",
  reading: "在读",
  unread: "待读",
  read: "已读",
  Log: "日志",
  Ask: "问题",
  Exp: "经验",
  How: "方法",
  Idea: "想法",
  Ref: "资料",
  none: "未分类",
};
const states: Record<Kind, string[]> = {
  note: ["none", "Log", "Ask", "Exp", "How", "Idea", "Ref"],
  task: ["Todo", "Doing", "Done"],
  clip: ["unread", "reading", "read"],
  project: ["Todo", "Doing", "Done"],
  area: [],
};
const all: Filter = {
  kind: "task",
  layout: "list",
  query: "",
  project: "",
  area: "",
  status: "",
  collection: "",
};
const tag = (x: Entry) => x.status || x.note_type || "none";
const when = (x: Entry) =>
  x.due_date || x.end_utc?.slice(0, 10) || x.plan_start || "";
export function Views({ c, id }: { c: Controls; id?: string }) {
  const { data: d } = c;
  const { runTask, notify, data: library, reload } = useLibrary();
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const saved = d.views.find((v) => v.id === id);
  const ownerProject = params.get("project") || "",
    ownerArea = params.get("area") || "";
  const [f, change] = useState<Filter>(
    saved?.filters || {
      ...all,
      project: params.get("project") || "",
      area: params.get("area") || "",
    },
  );
  const [error, fail] = useState(""),
    [moving, lock] = useState(false),
    [legacy, setLegacy] = useState<{ key: string; ids: string[] }>(),
    [undo, revert] = useState<{ id: string; revision: number }>();
  const { kind, project, area, query, status, layout, collection } = f;
  const [advanced, expand] = useState(false);
  const [name, setName] = useState<string>();
  const filters = [project, area, collection, status].filter(Boolean).length;
  const update = (part: Partial<Filter>) => change({ ...f, ...part });
  const old = d.collections.find((x) => x.id === collection);
  const condition = JSON.stringify([old?.id, old?.filters_json]);
  useEffect(() => {
    let ok = true;
    fail("");
    setLegacy(undefined);
    if (old)
      write("/ai/collections/preview", { filters: old.filters_json })
        .then((result) => {
          if (ok) setLegacy({ key: condition, ids: result.note_ids });
        })
        .catch(() => {
          if (ok) fail("合集条件已失效，请在知识与回顾核对来源。");
        });
    return () => {
      ok = false;
    };
  }, [condition, d]);
  if (id && !saved)
    return (
      <Empty>
        视图已删除或不可用。<Link to="/resources/views">返回总览</Link>
      </Empty>
    );
  const ownerScope = scope(d, kind, ownerProject, ownerArea);
  const restricted =
    (ownerProject && !d.projects.some((x) => x.id === ownerProject)) ||
    (ownerArea && !d.areas.some((x) => x.id === ownerArea)) ||
    (kind === "clip" && !d.enabled.clips) ||
    (["project", "area"].includes(kind) && !d.enabled.projects) ||
    (project && !d.projects.some((x) => x.id === project)) ||
    (area && !d.areas.some((x) => x.id === area)) ||
    (collection && !old);
  const source = {
    note: d.notes,
    task: d.tasks,
    project: d.projects,
    area: d.areas,
    clip: d.clips.filter((x) => !x.archived),
  }[kind];
  const matches = scope(d, kind, project, area);
  const words = query
    .toLowerCase()
    .split("|")
    .map((w) => w.trim())
    .filter(Boolean);
  const rows = restricted
    ? []
    : source.filter(
        (x) =>
          ownerScope(x) &&
          matches(x) &&
          (!collection ||
            (legacy?.key === condition && legacy.ids.includes(x.id))) &&
          (!status ||
            (status === "open" ? x.status !== "Done" : x.status === status)) &&
          (!words.length ||
            words.some((w) => x.title.toLowerCase().includes(w))),
      );
  const columns = states[kind];
  async function move(row: Entry, to: string, undoing = false) {
    if (moving || tag(row) === to || !columns.includes(to)) return;
    if (kind === "project" && to === "Done") {
      navigate("/projects/" + row.id + "?finish=1");
      return;
    }
    // 任务可直接重开，列表与看板共用同一套状态切换。
    if (
      kind !== "task" &&
      !(await ask({
        title: "更改状态",
        message: "将「" + row.title + "」改为" + labels[to] + "？",
        confirm: "更改状态",
      }))
    )
      return;
    lock(true);
    fail("");
    try {
      const verify = (record: Entry) => {
        if (!record || String(row.revision) !== String(record.revision))
          throw Error("资料已变化，请刷新并重新确认");
      };
      if (kind === "task") {
        const data = await api("/tasks/" + row.id);
        verify(data);
        const task = readTask(data);
        if (to === "Done" || task.done) {
          const result = await runTask({
            type: "task.complete",
            task,
            completed: to === "Done",
          });
          const latest = result.tasks.find((t) => t.id === row.id);
          revert(
            to === "Done" && latest
              ? { id: row.id, revision: Number(latest.revision) }
              : undefined,
          );
          if (latest && to !== "Done" && !undoing && latest.status !== to)
            notify("已重开至原状态，如需调整请再次移动");
        } else
          await runTask({
            type: "task.patch",
            task,
            fields: { status: to as "Doing" | "Todo" },
          });
      } else if (kind === "clip") {
        await c.save("clips/" + row.id, {
          expected_revision: String(row.revision),
          action: to,
        });
        return;
      } else if (kind === "note") {
        const n = await api("/notes/" + row.id);
        verify(n);
        await write(
          "/notes/" + row.id + "/metadata",
          { ...expected(n), note_type: to === "none" ? null : to },
          "PATCH",
        );
        await reload();
      } else if (kind === "project") {
        const s = await api("/projects");
        verify(s.projects.find((x: Entry) => x.id === row.id));
        await write("/projects", {
          ...expected(s.proof),
          action: "status",
          id: row.id,
          status: to,
        });
      }
      await c.refresh();
    } catch (e) {
      fail((e as Error).message);
    } finally {
      lock(false);
    }
  }
  async function createTask(e: FormEvent<HTMLFormElement>, column: string) {
    e.preventDefault();
    const form = e.currentTarget,
      title = String(new FormData(form).get("title")).trim();
    if (!title || moving) return;
    lock(true);
    fail("");
    try {
      await write("/tasks", { ...library!.taskScope, title, status: column });
      form.reset();
      await c.refresh();
      await reload();
    } catch (e) {
      fail((e as Error).message);
    } finally {
      lock(false);
    }
  }
  const item = (x: Entry) => (
    <div
      key={x.id}
      className="resource-row"
      data-done={kind === "task" && tag(x) === "Done"}
      draggable={layout === "board"}
      onDragStart={(e) =>
        e.dataTransfer.setData("application/gulunote-" + kind, x.id)
      }
    >
      <div>
        <Link to={href(kind, x.id)}>{x.title}</Link>
        {layout === "list" && when(x) && <small>{when(x)}</small>}
      </div>
      {["project", "clip"].includes(kind) && (
        <Star c={c} kind={kind} id={x.id} />
      )}
      {columns.length > 0 && (
        <select
          aria-label={x.title + " · 移动分类"}
          value={tag(x)}
          disabled={moving}
          onChange={(e) => move(x, e.target.value)}
        >
          {!columns.includes(tag(x)) && (
            <option value={tag(x)}>{labels[tag(x)] || "未映射"}</option>
          )}
          {columns.map((k) => (
            <option key={k} value={k}>
              {labels[k]}
            </option>
          ))}
        </select>
      )}
    </div>
  );
  return (
    <>
      <div className="resource-tools view-options">
        {!!d.views.length && (
          <div className="view-preset">
            <select
              aria-label="保存的视图"
              value={id || ""}
              onChange={(e) =>
                navigate("/resources/views/" + e.target.value + "?" + params)
              }
            >
              <option value="">对象总览</option>
              <Options items={d.views} />
            </select>
            {saved && (
              <>
                <Star c={c} kind="view" id={saved.id} />
                <button
                  className="icon-btn"
                  disabled={c.busy}
                  aria-label="删除视图"
                  title="删除视图"
                  onClick={async () => {
                    if (
                      await ask({
                        title: "删除视图",
                        message: "只删除这个保存的视图，其中的资料都会保留。",
                        confirm: "删除视图",
                        danger: true,
                      })
                    )
                      void c
                        .save("views/" + id + "/delete", {
                          expected_revision: String(saved.revision),
                        })
                        .then(() => navigate("/resources/views?" + params))
                        .catch(() => {});
                  }}
                >
                  <Icon name="trash" />
                </button>
              </>
            )}
          </div>
        )}
        <select
          aria-label="浏览对象"
          value={kind}
          onChange={(e) =>
            change({ ...all, kind: e.target.value as Kind, project, area })
          }
        >
          {Object.entries(kinds)
            .filter(
              ([k]) =>
                (k !== "clip" || d.enabled.clips) &&
                (!["project", "area"].includes(k) || d.enabled.projects),
            )
            .map(([k, v]) => (
              <option key={k} value={k}>
                {v}
              </option>
            ))}
        </select>
        <select
          aria-label="布局"
          value={layout}
          onChange={(e) => update({ layout: e.target.value })}
        >
          <option value="list">列表</option>
          <option value="table">表格</option>
          {columns.length > 0 && <option value="board">分类看板</option>}
          {kind === "task" && <option value="calendar">按日期</option>}
        </select>
        {name === undefined && (
          <button
            className="text-button view-save"
            disabled={c.busy || !!restricted}
            onClick={() => setName("")}
          >
            {id ? "另存为" : "保存视图"}
          </button>
        )}
      </div>
      {name !== undefined && (
        <form
          className="resource-tools view-naming"
          onSubmit={(e) => {
            e.preventDefault();
            if (!name.trim() || c.busy || restricted) return;
            void c
              .save("views", { title: name.trim(), filters: f })
              .then((r) => navigate("/resources/views/" + r.id + "?" + params))
              .catch(() => {});
          }}
        >
          <input
            autoFocus
            value={name}
            placeholder="视图名称"
            aria-label="视图名称"
            disabled={c.busy}
            onChange={(e) => setName(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Escape" && !e.nativeEvent.isComposing)
                setName(undefined);
            }}
          />
          <button
            className="primary"
            disabled={c.busy || !name.trim() || !!restricted}
          >
            保存
          </button>
          <button
            type="button"
            className="text-button"
            disabled={c.busy}
            onClick={() => setName(undefined)}
          >
            取消
          </button>
        </form>
      )}
      <div className="resource-controls view-controls">
        <span>{rows.length} 项</span>
        <input
          type="search"
          value={query}
          aria-label="筛选标题"
          placeholder="搜索标题"
          title="多个关键词用 | 分隔"
          onChange={(e) => update({ query: e.target.value })}
        />
        {(kind === "task" ||
          d.enabled.projects ||
          (kind === "note" && d.collections.length > 0) ||
          !!filters) && (
          <button
            className="text-button"
            aria-expanded={advanced}
            aria-controls="view-filters"
            onClick={() => expand(!advanced)}
          >
            <Icon name="filter" /> 筛选{filters > 0 && " · " + filters}
          </button>
        )}
      </div>
      {advanced && (
        <div id="view-filters" className="resource-filters">
          {kind === "note" && !!d.collections.length && (
            <select
              aria-label="限定合集"
              value={collection}
              onChange={(e) => update({ collection: e.target.value })}
            >
              <option value="">全部笔记</option>
              {d.collections.map((x) => (
                <option key={x.id} value={x.id}>
                  {x.name}
                </option>
              ))}
            </select>
          )}
          {kind === "task" && (
            <select
              aria-label="任务状态"
              value={status}
              onChange={(e) => update({ status: e.target.value })}
            >
              <option value="">全部状态</option>
              <option value="open">未完成</option>
              <option value="Done">已完成</option>
            </select>
          )}
          {d.enabled.projects && (
            <select
              aria-label="限定项目"
              value={project}
              disabled={!!ownerProject}
              onChange={(e) => update({ project: e.target.value })}
            >
              <option value="">所有项目</option>
              <Options items={d.projects} />
            </select>
          )}
          {d.enabled.projects && (
            <select
              aria-label="限定领域"
              value={area}
              disabled={!!ownerArea}
              onChange={(e) => update({ area: e.target.value })}
            >
              <option value="">所有领域</option>
              <Options items={d.areas} />
            </select>
          )}
          {!!(
            status ||
            collection ||
            (!ownerProject && project) ||
            (!ownerArea && area)
          ) && (
            <button
              className="text-button"
              onClick={() =>
                update({
                  collection: "",
                  status: "",
                  project: ownerProject,
                  area: ownerArea,
                })
              }
            >
              重置筛选
            </button>
          )}
        </div>
      )}
      {restricted && (
        <p role="alert">视图范围已失效，请核对项目、领域或合集。</p>
      )}
      {error && <p role="alert">{error}</p>}
      {undo && kind === "task" && (
        <p role="status">
          任务已完成{" "}
          <button
            className="text-button"
            onClick={() =>
              move({ ...undo, title: "", status: "Done" }, "Doing", true)
            }
          >
            撤销
          </button>
        </p>
      )}
      {layout === "board" ? (
        <div className="resource-board">
          {[...new Set([...columns, ...rows.map(tag)])].map((k) => (
            <section
              key={k}
              onDragOver={(e) => e.preventDefault()}
              onDrop={(e) => {
                e.preventDefault();
                const x = rows.find(
                  (r) =>
                    r.id ===
                    e.dataTransfer.getData("application/gulunote-" + kind),
                );
                if (x) void move(x, k);
              }}
            >
              <b>
                {labels[k] || "未映射"} ·{" "}
                {rows.filter((r) => tag(r) === k).length}
              </b>
              {rows.filter((r) => tag(r) === k).map(item)}
              {kind === "task" && k !== "Done" && !project && !area && (
                <form onSubmit={(e) => createTask(e, k)}>
                  <input
                    name="title"
                    aria-label={"新建" + labels[k] + "任务"}
                    placeholder="＋ 输入任务后回车"
                    disabled={moving}
                  />
                </form>
              )}
            </section>
          ))}
        </div>
      ) : layout === "calendar" ? (
        [...new Set(rows.map((x) => when(x) || "未安排"))].sort().map((day) => (
          <section key={day}>
            <b>{day}</b>
            {rows.filter((x) => (when(x) || "未安排") === day).map(item)}
          </section>
        ))
      ) : layout === "table" ? (
        <table>
          <thead>
            <tr>
              <th>名称</th>
              <th>分类</th>
              <th>日期</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((x) => (
              <tr key={x.id} data-done={kind === "task" && tag(x) === "Done"}>
                <td>
                  <Link to={href(kind, x.id)}>{x.title}</Link>
                </td>
                <td>{labels[tag(x)] || tag(x)}</td>
                <td>{when(x) || "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        rows.map(item)
      )}
      {!rows.length && layout !== "board" && (
        <Empty>没有符合条件的{kinds[kind]}</Empty>
      )}
    </>
  );
}

export function Favorites({ c }: { c: Controls }) {
  const d = c.data;
  const [paused, pause] = useState(
      localStorage.getItem(historyKey() + ".paused") === "yes",
    ),
    [history, update] = useState(noteHistory);
  const entries = [
    ...d.notes
      .filter((n) => n.is_favorite)
      .map((n) => ({ kind: "note", x: n })),
    ...d.stars.flatMap((s) => {
      const x = (
        { clip: d.clips, project: d.projects, view: d.views } as Record<
          string,
          Entry[]
        >
      )[s.kind]?.find((x) => x.id === s.target_id);
      return x ? [{ kind: s.kind, x }] : [];
    }),
  ].map(({ kind, x }) => ({
    kind,
    x,
    group:
      d.stars.find((s) => s.kind === kind && s.target_id === x.id)?.group_id ||
      "",
  }));
  function move(id: string, to: string) {
    const item = entries.find((e) => e.x.id === id);
    if (item && item.group !== to)
      void c
        .save("stars", {
          target_id: id,
          kind: item.kind,
          previous_group: item.group || null,
          group_id: to || null,
        })
        .catch(() => {});
  }
  return (
    <>
      <button
        className="secondary"
        onClick={async () => {
          const title = await askText({
            title: "新建收藏组",
            message: "为收藏组取一个名称。",
            input: { label: "组名", maxLength: 128 },
            confirm: "创建",
          });
          if (title) void c.save("groups", { title }).catch(() => {});
        }}
      >
        ＋ 新建组
      </button>
      {[{ id: "", title: "未分组", revision: 0 }, ...d.groups].map((g) => (
        <section
          className="resource-group"
          key={g.id}
          onDragOver={(e) => e.preventDefault()}
          onDrop={(e) => {
            e.preventDefault();
            move(e.dataTransfer.getData("application/gulunote-star"), g.id);
          }}
        >
          <b>{g.title}</b>{" "}
          {g.id && (
            <button
              className="text-button"
              onClick={async () => {
                if (
                  await ask({
                    title: "删除收藏组",
                    message: "组内的收藏会移回未分组，不会被删除。",
                    confirm: "删除组",
                    danger: true,
                  })
                )
                  void c
                    .save("groups/" + g.id + "/delete", {
                      expected_revision: String(g.revision),
                    })
                    .catch(() => {});
              }}
            >
              删除组
            </button>
          )}
          {entries
            .filter((e) => e.group === g.id)
            .map(({ kind, x }) => (
              <div
                className="resource-row"
                key={x.id}
                draggable
                onDragStart={(e) =>
                  e.dataTransfer.setData("application/gulunote-star", x.id)
                }
              >
                <div>
                  <Link to={href(kind, x.id)}>{x.title}</Link>
                </div>
                {kind !== "note" && <Star c={c} kind={kind} id={x.id} />}
                <select
                  value={g.id}
                  aria-label={x.title + " · 移动到组"}
                  onChange={(e) => move(x.id, e.target.value)}
                >
                  <option value="">未分组</option>
                  <Options items={d.groups} />
                </select>
              </div>
            ))}
        </section>
      ))}
      <div className="resource-tools">
        <b>最近打开的笔记</b>
        <button
          className="secondary"
          onClick={() => {
            localStorage.setItem(
              historyKey() + ".paused",
              paused ? "no" : "yes",
            );
            pause(!paused);
          }}
        >
          {paused ? "恢复记录" : "停止记录"}
        </button>
        <button
          className="text-button"
          onClick={() => {
            localStorage.removeItem(historyKey());
            update([]);
          }}
        >
          清空
        </button>
      </div>
      {history.map((id) => {
        const n = d.notes.find((x) => x.id === id);
        return (
          n && (
            <div className="resource-row" key={id}>
              <Link to={"/notes/" + id}>{n.title}</Link>
            </div>
          )
        );
      })}
    </>
  );
}

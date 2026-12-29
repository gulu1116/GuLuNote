import { ask } from "../lib/confirm";
import { useEffect, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { useLibrary } from "../data/context";
import { api, write } from "../data/session";
import { sectionNames, type Section } from "../data/types";
import { folderPath, relativeTime } from "../lib/domain";
import { type Collection, type SmartFilters } from "../lib/knowledge";
import { WorkflowRunner } from "./WorkflowRunner";
import { NoteList } from "./NoteList";
import { ErrorMessage, Icon } from "./Primitives";
import { ProjectCard } from "./ProjectCard";
type Match = { id: string; title: string; updated_at: string };

export function SmartCollections({ onCardSaved }: { onCardSaved: () => void }) {
  const { data } = useLibrary(),
    navigate = useNavigate();
  const [items, setItems] = useState<Collection[]>([]),
    [id, setId] = useState(""),
    [name, setName] = useState(""),
    [revision, setRevision] = useState("0"),
    [filters, setFilters] = useState<SmartFilters>({}),
    [query, setQuery] = useState(""),
    [matches, setMatches] = useState<Match[]>(),
    [limit, setLimit] = useState(50),
    [editing, setEditing] = useState(false),
    [loading, setLoading] = useState(true),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [project, setProject] = useState(false);
  const ids = matches?.map((item) => item.id) || [];
  const notes = new Map(data!.notes.map((n) => [n.id, n]));
  const [params] = useSearchParams();
  const target = params.get("collection");
  useEffect(() => {
    let live = true;
    setLoading(true);
    choose();
    setEditing(false);
    void api("/ai/collections")
      .then(async (r) => {
        if (!live) return;
        setItems(r.items);
        if (target) {
          const item = r.items.find((c: Collection) => c.id === target);
          if (!item) throw Error("原合集已失效，请重新选择");
          choose(item);
          const result = await write("/ai/collections/preview", {
            filters: item.filters_json,
          });
          if (live) setMatches(result.items);
        }
      })
      .catch((e) => {
        if (live) setError(e.message);
      })
      .finally(() => {
        if (live) setLoading(false);
      });
    return () => {
      live = false;
    };
  }, [target]);
  const choose = (c?: Collection) => {
    setQuery("");
    setId(c?.id || "");
    setName(c?.name || "");
    setRevision(c?.revision || "0");
    setFilters(c?.filters_json || {});
    setMatches(undefined);
    setLimit(50);
    setProject(false);
    setError("");
  };
  const change = (next: SmartFilters) => {
    setFilters(next);
    setMatches(undefined);
    setLimit(50);
    setProject(false);
  };
  const preview = async (selected = filters) => {
    setBusy(true);
    try {
      const r = await write("/ai/collections/preview", { filters: selected });
      setMatches(r.items);
      setError("");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const describe = (f: SmartFilters = {}) => {
    const parts: string[] = [];
    if (f.section)
      parts.push(`分区：${sectionNames[f.section as Section] || f.section}`);
    if (f.folder_id) {
      const folder = data!.folders.find((row) => row.id === f.folder_id);
      parts.push(
        folder
          ? `目录：${folderPath(data!.folders, folder.id, folder.section)}`
          : "所选目录当前不可用",
      );
    }
    if (f.tag) parts.push(`标签：${f.tag}`);
    if (f.days) parts.push(`最近 ${f.days} 天修改`);
    if (f.pending_task !== undefined)
      parts.push(
        f.pending_task ? "有关联的未完成待办" : "没有关联的未完成待办",
      );
    return parts.join(" · ") || "所有未归档笔记";
  };
  const save = async () => {
    setBusy(true);
    try {
      const r = await write("/ai/collections", {
        id: id || undefined,
        expected_revision: revision,
        name: name.trim(),
        filters,
      });
      if (!id) {
        navigate("/knowledge?collection=" + r.id);
        return;
      }
      setName(name.trim());
      setRevision(r.revision);
      setItems(
        items.map((c) =>
          c.id === id
            ? {
                ...c,
                name: name.trim(),
                revision: r.revision,
                filters_json: filters,
              }
            : c,
        ),
      );
      setEditing(false);
      setError("");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  async function remove() {
    if (
      !(await ask({
        title: "删除合集",
        message: "删除这个合集？原笔记会保留。",
        confirm: "删除合集",
        danger: true,
      }))
    )
      return;
    setBusy(true);
    try {
      await write(`/ai/collections/${id}/delete`, {
        expected_revision: revision,
      });
      navigate("/knowledge", { replace: true });
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  if (loading) return <p role="status">正在读取合集…</p>;
  if (!id && !editing)
    return (
      <section className="collection-list">
        <div className="knowledge-bar">
          <p>
            {items.length
              ? "我的合集 · " + items.length
              : "按标签、目录或时间自动汇集笔记，原文仍留在原处。"}
          </p>
          <button className="primary" onClick={() => setEditing(true)}>
            <Icon name="plus" />
            新建合集
          </button>
        </div>
        <ErrorMessage message={error} />
        {items.map((item) => (
          <Link
            key={item.id}
            className="collection-link"
            to={"/knowledge?collection=" + item.id}
          >
            <Icon name="layers" />
            <span>
              <strong>{item.name}</strong>
              <small>{describe(item.filters_json)}</small>
            </span>
            <Icon name="arrow" />
          </Link>
        ))}
      </section>
    );
  return (
    <section className="collection-view">
      <div className="knowledge-bar">
        <button
          className="text-button"
          disabled={busy}
          onClick={() => {
            if (id) navigate("/knowledge");
            else {
              choose();
              setEditing(false);
            }
          }}
        >
          <Icon name="chevron-left" />
          全部合集
        </button>
        {id && !editing && (
          <button
            className="secondary"
            disabled={busy}
            onClick={() => setEditing(true)}
          >
            <Icon name="edit" />
            编辑条件
          </button>
        )}
      </div>
      {editing ? (
        <fieldset className="collection-form" disabled={busy}>
          <details>
            <summary>用一句话设置条件</summary>
            <textarea
              className="form-input"
              aria-label="合集条件描述"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="最近两周工作区中有未完成待办的笔记"
            />
            <WorkflowRunner
              context="collection-filters"
              workflow="collection"
              scope={{ kind: "all" }}
              prompt={query}
              button="解释筛选条件"
              disabled={!query.trim()}
            >
              {(job) => (
                <div>
                  <p>{job.result_json?.answer}</p>
                  {job.result_json?.unsupported && (
                    <p role="status">
                      暂不支持：{job.result_json.unsupported}
                      。请修改描述或手动设置条件。
                    </p>
                  )}
                  <p>{describe(job.result_json?.filters as SmartFilters)}</p>
                  <button
                    className="secondary"
                    disabled={!!job.result_json?.unsupported}
                    onClick={() =>
                      change((job.result_json?.filters as SmartFilters) || {})
                    }
                  >
                    采用条件
                  </button>
                </div>
              )}
            </WorkflowRunner>
          </details>
          <div className="settings-fields">
            <label>
              合集名称
              <input
                className="form-input"
                aria-label="合集名称"
                autoFocus
                placeholder="给合集起个名字"
                value={name}
                maxLength={128}
                onChange={(e) => setName(e.target.value)}
              />
            </label>
            <label>
              分区
              <select
                className="form-input"
                aria-label="合集分区"
                value={filters.section || ""}
                onChange={(e) =>
                  change({
                    ...filters,
                    section: e.target.value || undefined,
                    folder_id: undefined,
                  })
                }
              >
                <option value="">所有分区</option>
                {Object.entries(sectionNames).map(([s, n]) => (
                  <option key={s} value={s}>
                    {n}
                  </option>
                ))}
              </select>
            </label>
            <label>
              目录
              <select
                className="form-input"
                aria-label="合集目录"
                value={filters.folder_id || ""}
                onChange={(e) =>
                  change({ ...filters, folder_id: e.target.value || undefined })
                }
              >
                <option value="">不限定目录</option>
                {data!.folders
                  .filter(
                    (f) => !filters.section || f.section === filters.section,
                  )
                  .map((f) => (
                    <option key={f.id} value={f.id}>
                      {folderPath(data!.folders, f.id, f.section)}
                    </option>
                  ))}
              </select>
            </label>
            <label>
              标签
              <input
                className="form-input"
                aria-label="合集标签"
                value={filters.tag || ""}
                onChange={(e) =>
                  change({ ...filters, tag: e.target.value || undefined })
                }
              />
            </label>
            <label>
              最近修改天数
              <input
                className="form-input"
                aria-label="最近修改天数"
                placeholder="不限"
                type="number"
                min={1}
                max={3650}
                value={filters.days || ""}
                onChange={(e) =>
                  change({
                    ...filters,
                    days: e.target.value ? Number(e.target.value) : undefined,
                  })
                }
              />
            </label>
            <label>
              关联待办
              <select
                className="form-input"
                aria-label="合集待办条件"
                value={
                  filters.pending_task === undefined
                    ? ""
                    : String(filters.pending_task)
                }
                onChange={(e) =>
                  change({
                    ...filters,
                    pending_task:
                      e.target.value === ""
                        ? undefined
                        : e.target.value === "true",
                  })
                }
              >
                <option value="">不限定</option>
                <option value="true">有未完成待办</option>
                <option value="false">没有未完成待办</option>
              </select>
            </label>
          </div>

          <div className="action-row">
            {id && (
              <button className="text-button" onClick={() => void remove()}>
                删除合集
              </button>
            )}
            <button
              className="secondary"
              onClick={() => {
                const original = items.find((item) => item.id === id);
                choose(original);
                setEditing(false);
                if (original) void preview(original.filters_json);
              }}
            >
              取消
            </button>
            <button
              className={matches ? "secondary" : "primary"}
              onClick={() => void preview()}
            >
              预览匹配笔记
            </button>
            {matches && (
              <button
                className="primary"
                disabled={!name.trim()}
                onClick={() => void save()}
              >
                保存合集
              </button>
            )}
          </div>
        </fieldset>
      ) : (
        <>
          <h2>{name}</h2>
          <p className="inline-note">{describe(filters)}</p>
        </>
      )}
      <ErrorMessage
        message={error}
        retry={id && !editing ? () => void preview() : undefined}
      />
      {busy && <p role="status">正在处理…</p>}
      {matches && (
        <>
          <div className="knowledge-bar">
            <strong role="status">匹配 {matches.length} 篇笔记</strong>
            {!editing && !!ids.length && (
              <div className="action-row">
                <button
                  className="secondary"
                  onClick={() => navigate("/assistant?collection=" + id)}
                >
                  <Icon name="spark" />
                  向合集提问
                </button>
                <button
                  className="secondary"
                  aria-expanded={project}
                  onClick={() => setProject(!project)}
                >
                  {project ? "收起接续卡" : "创建项目接续卡"}
                </button>
              </div>
            )}
          </div>
          {project && !editing && (
            <ProjectCard
              key={id}
              scope={{
                kind: "selected_notes",
                note_ids: ids,
                collection_id: id,
              }}
              scopeRef={{ collection: id }}
              title={name + " · 接续"}
              onSaved={onCardSaved}
            />
          )}
          {matches.slice(0, limit).map((row) => {
            const note = notes.get(row.id);
            return note ? (
              <NoteList key={row.id} notes={[note]} showActions compact />
            ) : (
              <Link
                className="collection-link"
                key={row.id}
                to={"/notes/" + row.id}
              >
                <strong>{row.title}</strong>
                <time dateTime={row.updated_at}>
                  {relativeTime(row.updated_at)}
                </time>
              </Link>
            );
          })}
          {matches.length > limit && (
            <button className="secondary" onClick={() => setLimit(limit + 50)}>
              加载更多
            </button>
          )}
        </>
      )}
    </section>
  );
}

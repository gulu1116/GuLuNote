import { primaryButton, secondaryButton, textButton } from "./buttons";
import { observeResult } from "../lib/observe";
import { bindValue, fixedSelect, entryOption } from "./options";
import { findById } from "../lib/group-by";
import { useSubmission } from "../hooks/submission";
import { confirmDanger } from "../lib/confirm";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { useLibrary } from "../data/context";
import { libraryScope, write } from "../data/session";
import { sectionNames, type Section } from "../data/types";
import { folderOptions } from "./FolderPicker";
import { folderPath, notesById, relativeTime } from "../lib/domain";
import {
  listCollections,
  matchNotes,
  requireCollection,
  type Collection,
  type Match,
  type SmartFilters,
} from "../data/collections";
import { WorkflowRunner } from "./WorkflowRunner";
import { NoteList } from "./NoteList";
import { ErrorMessage, Icon } from "./Primitives";
import { ProjectCard } from "./ProjectCard";

export type CollectionDraft = Collection & { query: string; pending?: Promise<unknown> };

export function SmartCollections({ target, drafts, onCardSaved }: {
  target: string | null;
  drafts: Map<string, CollectionDraft>;
  onCardSaved: () => void;
}) {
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
    [project, setProject] = useState(false);
  const { busy, error, setError, submit } = useSubmission({
    clearOnStart: false,
  });
  const ids = matches?.map((item) => item.id) || [];
  const notes = notesById(data!.notes);
  const library = libraryScope();
  const active = useRef(false);
  const current = () => active.current && libraryScope() === library;
  useLayoutEffect(() => {
    active.current = true;
    return () => { active.current = false; };
  }, []);

  // The parent keys this page by library and target. Keep only unsaved
  // fields in memory while the collections tab is open, never old matches.
  useLayoutEffect(() => {
    if (editing)
      drafts.set(library, { id, name, query, revision, filters_json: filters });
    else if (!loading && !error) drafts.delete(library);
  }, [editing, name, query, revision, filters, id, loading, error]);

  async function commit(path: string, body: object) {
    if (!current()) return;
    const draft = drafts.get(library);
    const pending = write(path, body);
    if (draft) draft.pending = pending;
    const result = await pending;
    if (drafts.get(library) === draft) drafts.delete(library);
    return result;
  }

  async function list() {
    const pending = drafts.get(library)?.pending;
    if (pending) await pending.catch(() => {});
    if (!current()) return { items: [] };
    return listCollections();
  }
  useEffect(() => {
    const controller = new AbortController();
    return observeResult(
      list(),
      async (r) => {
        if (!current()) return;
        setItems(r.items);
        const draft = drafts.get(library);
        if (draft && draft.id === (target || "")) {
          choose(draft);
          setQuery(draft.query);
          setEditing(true);
          return;
        }
        if (target) {
          const item = requireCollection(r, target, "原合集已失效，请重新选择");
          choose(item);
          const result = await matchNotes(item.filters_json);
          if (!controller.signal.aborted) setMatches(result.items);
        }
      },
      (e) => setError(e.message),
      { controller, settled: () => setLoading(false) },
    );
  }, [target]);
  const choose = (c?: Collection) => {
    setQuery("");
    setId(c?.id || "");
    setName(c?.name || "");
    setRevision(c?.revision || "0");
    change(c?.filters_json || {});
    setError("");
  };
  const change = (next: SmartFilters) => {
    setFilters(next);
    setMatches(undefined);
    setLimit(50);
    setProject(false);
  };
  const preview = (selected = filters) =>
    submit(
      () => matchNotes(selected),
      (r) => {
        setMatches(r.items);
        setError("");
      },
    );
  const describe = (f: SmartFilters = {}) => {
    const parts: string[] = [];
    if (f.section)
      parts.push(`分区：${sectionNames[f.section as Section] || f.section}`);
    if (f.folder_id) {
      const folder = findById(data!.folders, f.folder_id);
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
  const save = () => {
    const title = name.trim();
    return submit(
      () =>
        commit("/ai/collections", {
          id: id || undefined,
          expected_revision: revision,
          name: title,
          filters,
        }),
      (r) => {
        if (!current()) return;
        if (!id) {
          navigate("/knowledge?collection=" + r.id);
          return;
        }
        setName(title);
        setRevision(r.revision);
        setItems(
          items.map((c) =>
            c.id === id
              ? {
                  ...c,
                  name: title,
                  revision: r.revision,
                  filters_json: filters,
                }
              : c,
          ),
        );
        setEditing(false);
        setError("");
      },
    );
  };
  async function remove() {
    if (
      !(await confirmDanger("删除合集", "删除这个合集？原笔记会保留。"))
    )
      return;
    return submit(
      () =>
        commit(`/ai/collections/${id}/delete`, {
          expected_revision: revision,
        }),
      () => current() && navigate("/knowledge", { replace: true }),
    );
  }

  const owner = data!.preferences.settingsScope;
  if (loading || (owner && library !== owner))
    return <p role="status">正在读取合集…</p>;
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
              {...bindValue(query, setQuery)}
              placeholder="最近两周工作区中有未完成待办的笔记"
            />
            <WorkflowRunner
              context="collection-filters"
              workflow="collection"
              scope={{ kind: "all" }}
              prompt={query}
              button="解释筛选条件"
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
                  {secondaryButton(
                    "采用条件",
                    () =>
                      change((job.result_json?.filters as SmartFilters) || {}),
                    !!job.result_json?.unsupported,
                  )}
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
                {Object.entries(sectionNames).map(entryOption)}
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
                {folderOptions(
                  data!.folders,
                  filters.section
                    ? data!.folders.filter((f) => f.section === filters.section)
                    : undefined,
                )}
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
              {fixedSelect(
                { "": "不限定", true: "有未完成待办", false: "没有未完成待办" },
                filters.pending_task === undefined
                  ? ""
                  : String(filters.pending_task),
                (next) =>
                  change({
                    ...filters,
                    pending_task: next === "" ? undefined : next === "true",
                  }),
                { className: "form-input", "aria-label": "合集待办条件" },
              )}
            </label>
          </div>

          <div className="action-row">
            {id && textButton("删除合集", () => void remove())}
            {secondaryButton("取消", () => {
              const original = items.find((item) => item.id === id);
              choose(original);
              setEditing(false);
              if (original) void preview(original.filters_json);
            })}
            <button
              className={matches ? "secondary" : "primary"}
              onClick={() => void preview()}
            >
              预览匹配笔记
            </button>
            {matches &&
              primaryButton("保存合集", () => void save(), !name.trim())}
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
              onSaved={() => current() && onCardSaved()}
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
          {matches.length > limit &&
            secondaryButton("加载更多", () => setLimit(limit + 50))}
        </>
      )}
    </section>
  );
}

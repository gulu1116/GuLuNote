import { useEffect, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { useLibrary } from "../data/context";
import { api, write } from "../data/server";
import { sectionNames, type Section } from "../data/types";
import { folderPath } from "../lib/domain";
import { type Collection, type SmartFilters } from "../lib/knowledge";
import { WorkflowRunner } from "./WorkflowRunner";
import { NoteList } from "./NoteList";
import { ErrorMessage } from "./Primitives";
import { ProjectCard } from "./ProjectCard";
export function SmartCollections({ onCardSaved }: { onCardSaved: () => void }) {
  const { data } = useLibrary(),
    navigate = useNavigate();
  const [items, setItems] = useState<Collection[]>([]),
    [id, setId] = useState(""),
    [name, setName] = useState(""),
    [revision, setRevision] = useState("0"),
    [filters, setFilters] = useState<SmartFilters>({}),
    [query, setQuery] = useState(""),
    [ids, setIds] = useState<string[]>([]),
    [previewed, setPreviewed] = useState(false),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [project, setProject] = useState(false);
  const load = () => api("/ai/collections").then((r) => setItems(r.items));
  const [params] = useSearchParams();
  const target = params.get("collection");
  useEffect(() => {
    let live = true;
    void api("/ai/collections")
      .then((r) => {
        if (!live) return;
        setItems(r.items);
        if (target) {
          const item = r.items.find((c: Collection) => c.id === target);
          if (item) choose(item);
          else setError("原合集已失效，请重新选择");
        }
      })
      .catch((e) => {
        if (live) setError(e.message);
      });
    return () => {
      live = false;
    };
  }, [target]);
  const choose = (c?: Collection) => {
    setId(c?.id || "");
    setName(c?.name || "");
    setRevision(c?.revision || "0");
    setFilters(c?.filters_json || {});
    setPreviewed(false);
    setProject(false);
    setError("");
  };
  const change = (next: SmartFilters) => {
    setFilters(next);
    setPreviewed(false);
    setProject(false);
  };
  const preview = async () => {
    setBusy(true);
    try {
      const r = await write("/ai/collections/preview", { filters });
      setIds(r.note_ids);
      setPreviewed(true);
      setError("");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const stable = (f: SmartFilters) =>
    JSON.stringify(
      Object.entries(f)
        .filter(([, v]) => v !== undefined)
        .sort(([a], [b]) => a.localeCompare(b)),
    );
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
    return parts.join("；") || "所有有效笔记（没有添加筛选条件）";
  };
  const savedMatches =
    !!id &&
    stable(items.find((c) => c.id === id)?.filters_json || {}) ===
      stable(filters);
  const save = async () => {
    setBusy(true);
    try {
      const r = await write("/ai/collections", {
        id: id || undefined,
        expected_revision: revision,
        name,
        filters,
      });
      await load();
      setId(r.id);
      setRevision(r.revision);
      setError("");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <section>
      <p>合集按条件展示笔记，不移动或复制原资料。删除合集也不会删除笔记。</p>
      <div className="action-row">
        <label>
          已有合集
          <select
            className="form-input"
            aria-label="已有合集"
            value={id}
            onChange={(e) => choose(items.find((c) => c.id === e.target.value))}
          >
            <option value="">新建合集</option>
            {items.map((c) => (
              <option value={c.id} key={c.id}>
                {c.name}
              </option>
            ))}
          </select>
        </label>
        <button className="secondary" onClick={() => choose()}>
          新建合集
        </button>
      </div>
      <details>
        <summary>用一句话设置条件</summary>
        <textarea
          className="form-input"
          aria-label="合集条件描述"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="例如：最近两周工作区中有未完成待办的笔记"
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
                采用这些条件并手动核对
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
              .filter((f) => !filters.section || f.section === filters.section)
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
                  e.target.value === "" ? undefined : e.target.value === "true",
              })
            }
          >
            <option value="">不限定</option>
            <option value="true">有未完成待办</option>
            <option value="false">没有未完成待办</option>
          </select>
        </label>
      </div>
      <ErrorMessage message={error} />
      <div className="action-row">
        <button
          className="secondary"
          disabled={busy}
          onClick={() => void preview()}
        >
          预览匹配笔记
        </button>
        <button
          className="primary"
          disabled={busy || !name.trim() || !previewed}
          onClick={() => void save()}
        >
          确认保存合集
        </button>
        {id && (
          <button
            className="text-button"
            disabled={busy}
            onClick={() =>
              void write(`/ai/collections/${id}/delete`, {
                expected_revision: revision,
              })
                .then(async () => {
                  choose();
                  await load();
                })
                .catch((e) => setError(e.message))
            }
          >
            删除这个合集
          </button>
        )}
      </div>
      {previewed && (
        <>
          <p role="status">
            匹配 {ids.length}{" "}
            篇。这里先显示前50篇；问答和接续卡使用本次实际匹配的范围。
          </p>
          <div className="action-row">
            <button
              className="secondary"
              disabled={!savedMatches || !ids.length}
              onClick={() => navigate("/assistant?collection=" + id)}
            >
              向合集提问
            </button>
            <button
              className="secondary"
              disabled={!savedMatches || !ids.length}
              onClick={() => setProject(!project)}
            >
              创建项目接续卡
            </button>
          </div>
          <NoteList
            notes={data!.notes.filter((n) => ids.includes(n.id)).slice(0, 50)}
            showActions
          />
          {project && (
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
        </>
      )}
    </section>
  );
}

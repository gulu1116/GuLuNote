import { demoMode } from "../data/repository";
import { searchServer } from "../data/server";
import { useEffect, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { useLibrary } from "../data/context";
import { sectionNames } from "../data/types";
import {
  searchNotes,
  folderPath,
  excerpt,
  relativeTime,
  descendants,
} from "../lib/domain";
import { PageHead, Icon, Empty } from "../components/Primitives";
function Highlight({ text, query }: { text: string; query: string }) {
  if (!query.trim()) return <>{text}</>;
  const q = query.toLocaleLowerCase(),
    idx = text.toLocaleLowerCase().indexOf(q);
  if (idx < 0) return <>{text}</>;
  return (
    <>
      {text.slice(0, idx)}
      <mark>{text.slice(idx, idx + q.length)}</mark>
      {text.slice(idx + q.length)}
    </>
  );
}
export function Search() {
  const { data } = useLibrary();
  const navigate = useNavigate(),
    [params, setParams] = useSearchParams();
  const q = params.get("q") || "";
  const [input, setInput] = useState(q),
    [scope, setScope] = useState(params.get("scope") || "all"),
    [tag, setTag] = useState(""),
    [favorite, setFavorite] = useState(false),
    [sort, setSort] = useState("relevance"),
    [days, setDays] = useState("all"),
    [createdDays, setCreatedDays] = useState("all"),
    [limit, setLimit] = useState(30),
    [composing, setComposing] = useState(false),
    [recent, setRecent] = useState<string[]>(() => {
      try {
        return JSON.parse(localStorage.getItem("gulunote.searches") || "[]");
      } catch {
        return [];
      }
    });
  useEffect(() => setInput(q), [q]);
  useEffect(() => {
    if (composing || input === q) return;
    const t = setTimeout(() => setParams({ q: input }), 250);
    return () => clearTimeout(t);
  }, [input, q, composing, setParams]);
  const saveRecent = (text: string) => {
    if (!text.trim()) return;
    const next = [
      text.trim(),
      ...recent.filter((x) => x !== text.trim()),
    ].slice(0, 20);
    setRecent(next);
    try {
      localStorage.setItem("gulunote.searches", JSON.stringify(next));
    } catch {}
  };
  const [serverIds, setServerIds] = useState<string[]>([]),
    [searchError, setSearchError] = useState("");
  const [searching, setSearching] = useState(!demoMode);
  useEffect(() => {
    setLimit(30);
    if (demoMode) return;
    const ctrl = new AbortController();
    setSearchError("");
    setServerIds([]);
    setSearching(true);
    searchServer(q, scope, tag, favorite, sort, ctrl.signal, days, createdDays)
      .then((ids) => {
        if (!ctrl.signal.aborted) setServerIds(ids);
      })
      .catch((e) => {
        if (!ctrl.signal.aborted) setSearchError(e.message);
      })
      .finally(() => {
        if (!ctrl.signal.aborted) setSearching(false);
      });
    return () => ctrl.abort();
  }, [q, scope, tag, favorite, sort, days, createdDays, data]);
  const scoped = data!.notes
    .filter(
      (n) =>
        scope === "all" ||
        n.section === scope ||
        (n.folderId && descendants(data!.folders, scope).has(n.folderId)),
    )
    .filter(
      (n) =>
        (!tag || n.tags.includes(tag)) &&
        (!favorite || n.favorite) &&
        (createdDays === "all" ||
          new Date(n.createdAt).getTime() >=
            Date.now() - Number(createdDays) * 86400000) &&
        (days === "all" ||
          new Date(n.updatedAt).getTime() >=
            Date.now() - Number(days) * 86400000),
    );
  const assetIds = new Set(
    data!.assets
      .filter(
        (a) => q && a.name.toLocaleLowerCase().includes(q.toLocaleLowerCase()),
      )
      .map((a) => a.noteId),
  );
  let results = demoMode
    ? searchNotes(scoped, q)
    : serverIds.flatMap((id) => {
        const n = scoped.find((n) => n.id === id);
        return n ? [n] : [];
      });
  for (const n of demoMode ? scoped : [])
    if (assetIds.has(n.id) && !results.some((x) => x.id === n.id))
      results.push(n);
  if (sort === "time")
    results.sort((a, b) => b.updatedAt.localeCompare(a.updatedAt));
  return (
    <section className="content-panel glass">
      <PageHead
        kicker="FIND YOUR NOTES"
        title="从一个词，找回一段思路"
        description="关键词查找只使用知识库内容，不会自动发起 AI 调用。"
      />
      {searchError && <p role="alert">{searchError}</p>}
      <form
        className="search-form"
        onSubmit={(e) => {
          e.preventDefault();
          setParams({ q: input });
          saveRecent(input);
        }}
      >
        <Icon name="search" />
        <input
          aria-label="关键词"
          placeholder="搜索标题、正文或附件文件名"
          value={input}
          onCompositionStart={() => setComposing(true)}
          onCompositionEnd={() => setComposing(false)}
          onChange={(e) => setInput(e.target.value)}
        />
        <button className="primary">搜索</button>
      </form>
      <div className="filter-row">
        <select
          className="secondary"
          aria-label="搜索范围"
          value={scope}
          onChange={(e) => setScope(e.target.value)}
        >
          <option value="all">范围：全部笔记</option>
          {Object.entries(sectionNames).map(([id, t]) => (
            <option key={id} value={id}>
              {t}
            </option>
          ))}
          {data!.folders.map((f) => (
            <option key={f.id} value={f.id}>
              {folderPath(data!.folders, f.id, f.section)}
            </option>
          ))}
        </select>
        <select
          className="secondary"
          aria-label="标签筛选"
          value={tag}
          onChange={(e) => setTag(e.target.value)}
        >
          <option value="">全部标签</option>
          {[...new Set(data!.notes.flatMap((n) => n.tags))].map((t) => (
            <option key={t}>{t}</option>
          ))}
        </select>
        <select
          className="secondary"
          aria-label="修改时间"
          value={days}
          onChange={(e) => setDays(e.target.value)}
        >
          <option value="all">修改时间：全部</option>
          <option value="7">最近 7 天</option>
          <option value="30">最近 30 天</option>
        </select>
        <select
          className="secondary"
          aria-label="创建时间"
          value={createdDays}
          onChange={(e) => setCreatedDays(e.target.value)}
        >
          <option value="all">创建时间：全部</option>
          <option value="7">最近 7 天创建</option>
          <option value="30">最近 30 天创建</option>
        </select>
        <button
          className={`secondary ${favorite ? "chosen" : ""}`}
          aria-pressed={favorite}
          onClick={() => setFavorite(!favorite)}
        >
          仅收藏
        </button>
        <select
          className="secondary"
          aria-label="排序"
          value={sort}
          onChange={(e) => setSort(e.target.value)}
        >
          <option value="relevance">排序：相关度</option>
          <option value="time">排序：修改时间</option>
        </select>
      </div>
      {!q && recent.length > 0 && (
        <div className="recent-searches">
          <span>最近搜索</span>
          {recent.map((t) => (
            <button className="tag" key={t} onClick={() => setParams({ q: t })}>
              {t}
            </button>
          ))}
          <button
            className="text-button"
            onClick={() => {
              setRecent([]);
              try {
                localStorage.removeItem("gulunote.searches");
              } catch {}
            }}
          >
            清空
          </button>
        </div>
      )}
      <p className="inline-note">
        {searching
          ? "正在查找…"
          : searchError
            ? "查询未完成，请重试。"
            : `找到 ${results.length} 篇笔记。`}
        附件只搜索文件名，不检索文件内容。
      </p>
      <div className="search-results">
        {results.slice(0, limit).map((n) => {
          const text = excerpt(n.body);
          const idx = text.toLowerCase().indexOf(q.toLowerCase());
          const snippet =
            (idx > 40 ? "…" : "") +
            text.slice(Math.max(0, idx - 40), Math.max(0, idx - 40) + 200);
          return (
            <button
              className="result-row"
              key={n.id}
              onClick={() => {
                saveRecent(q);
                navigate(`/notes/${n.id}?highlight=${encodeURIComponent(q)}`);
              }}
            >
              <h2>
                <Highlight text={n.title} query={q} />
              </h2>
              <small>
                {folderPath(data!.folders, n.folderId, n.section)} ·{" "}
                {relativeTime(n.updatedAt)}
              </small>
              <small>
                {n.favorite ? "★ 收藏 · " : ""}
                {n.tags.join(" · ")}
              </small>
              <p>
                <Highlight text={snippet} query={q} />
              </p>
              {assetIds.has(n.id) && <small>匹配附件文件名</small>}
            </button>
          );
        })}
        {!searching && !searchError && !results.length && (
          <Empty
            action={
              <button
                className="secondary"
                onClick={() => {
                  setScope("all");
                  setTag("");
                  setDays("all");
                  setCreatedDays("all");
                  setFavorite(false);
                }}
              >
                清空筛选
              </button>
            }
          >
            没有找到符合条件的笔记，请检查关键词或放宽范围。
          </Empty>
        )}
      </div>
      {results.length > limit && (
        <button className="text-button" onClick={() => setLimit(limit + 30)}>
          加载更多
        </button>
      )}
    </section>
  );
}

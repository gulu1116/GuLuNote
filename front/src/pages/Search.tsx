import "../styles/note-workspace.css";
import { moveNoteFocus } from "./note-list";
import { demoMode } from "../data/repository";
import { searchServer } from "../data/listing";
import { useEffect, useState, useRef } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { useLibrary } from "../data/context";
import { sectionNames, type Note } from "../data/types";
import {
  searchNotes,
  previewText,
  plainText,
  folderPath,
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
  const keyword = useRef<HTMLInputElement>(null);
  const q = params.get("q") || "";
  const [input, setInput] = useState(q),
    [limit, setLimit] = useState(30),
    [composing, setComposing] = useState(false),
    [recent, setRecent] = useState<string[]>(() => {
      try {
        return JSON.parse(localStorage.getItem("gulunote.searches") || "[]");
      } catch {
        return [];
      }
    });
  const [record, setRecord] = useState(() => {
    try {
      const off = localStorage.getItem("gulunote.searches.off");
      return off === "0" || (off === null && recent.length > 0);
    } catch {
      return false;
    }
  });
  const titleOnly = params.get("title") === "1";
  const scope = params.get("scope") || "all",
    tag = params.get("tag") || "",
    favorite = params.get("favorite") === "1",
    sort = params.get("sort") || "relevance",
    days = params.get("days") || "all",
    createdDays = params.get("createdDays") || "all";
  const filterCount = [
    scope !== "all",
    !!tag,
    favorite,
    sort !== "relevance",
    days !== "all",
    createdDays !== "all",
    titleOnly,
  ].filter(Boolean).length;
  const [expanded, setExpanded] = useState(filterCount > 0);
  const invalid =
    Array.from(params.keys()).some(
      (k) =>
        ![
          "q",
          "title",
          "scope",
          "tag",
          "favorite",
          "sort",
          "days",
          "createdDays",
        ].includes(k) || params.getAll(k).length > 1,
    ) ||
    !["relevance", "time"].includes(sort) ||
    [days, createdDays].some((d) => !["all", "7", "30"].includes(d)) ||
    ["title", "favorite"].some(
      (k) => params.has(k) && !["0", "1"].includes(params.get(k)!),
    );
  const filter = (key: string, value: string) =>
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        next.set(key, value);
        return next;
      },
      { replace: true },
    );
  const setScope = (v: string) => filter("scope", v),
    setTag = (v: string) => filter("tag", v),
    setFavorite = (v: boolean) => filter("favorite", v ? "1" : "0"),
    setSort = (v: string) => filter("sort", v),
    setDays = (v: string) => filter("days", v),
    setCreatedDays = (v: string) => filter("createdDays", v);
  const setQuery = (value: string) => filter("q", value);
  const scrollKey = "gulunote.search.scroll." + params.toString();
  useEffect(() => {
    const area = document.querySelector<HTMLElement>(".workspace");
    try {
      if (area) area.scrollTop = Number(sessionStorage.getItem(scrollKey) || 0);
    } catch {}
    return () => {
      try {
        if (area) sessionStorage.setItem(scrollKey, String(area.scrollTop));
      } catch {}
    };
  }, [scrollKey]);
  useEffect(() => setInput(q), [q]);
  useEffect(() => {
    if (composing || input === q) return;
    const t = setTimeout(() => setQuery(input), 250);
    return () => clearTimeout(t);
  }, [input, q, composing, setParams]);
  const saveRecent = (text: string) => {
    if (!text.trim() || !record) return;
    const next = [
      text.trim(),
      ...recent.filter((x) => x !== text.trim()),
    ].slice(0, 20);
    setRecent(next);
    try {
      localStorage.setItem("gulunote.searches", JSON.stringify(next));
    } catch {}
  };
  type Page = Awaited<ReturnType<typeof searchServer>>;
  const [serverMatches, setServerMatches] = useState<Page["items"]>([]),
    [next, setNext] = useState<string>(),
    [searchError, setSearchError] = useState("");
  const [searching, setSearching] = useState(!demoMode);
  const request = useRef<AbortController | null>(null);
  function load(cursor?: string) {
    request.current?.abort();
    const ctrl = new AbortController();
    request.current = ctrl;
    setSearching(true);
    setSearchError("");
    if (!cursor) {
      setServerMatches([]);
      setNext(undefined);
    }
    searchServer(
      q,
      scope,
      tag,
      favorite,
      sort,
      ctrl.signal,
      days,
      createdDays,
      cursor,
      titleOnly,
    )
      .then((page) => {
        if (ctrl.signal.aborted) return;
        setServerMatches((prev) =>
          Array.from(
            new Map(
              [...(cursor ? prev : []), ...page.items].map((n) => [n.id, n]),
            ).values(),
          ),
        );
        setNext(page.next);
      })
      .catch((e) => {
        if (!ctrl.signal.aborted) setSearchError(e.message);
      })
      .finally(() => {
        if (!ctrl.signal.aborted) setSearching(false);
      });
  }
  useEffect(() => {
    setLimit(30);
    if (invalid || demoMode || composing || input !== q) return;
    load();
    return () => request.current?.abort();
  }, [
    invalid,
    q,
    scope,
    tag,
    favorite,
    sort,
    days,
    createdDays,
    titleOnly,
    composing,
    input,
  ]);
  useEffect(() => {
    if (serverMatches.length && serverMatches.length <= 30)
      try {
        const area = document.querySelector<HTMLElement>(".workspace");
        if (area)
          area.scrollTop = Number(sessionStorage.getItem(scrollKey) || 0);
      } catch {}
  }, [serverMatches, scrollKey]);
  const byId = new Map(serverMatches.map((n) => [n.id, n]));
  const assetIds = new Set<string>();
  if (q && (demoMode || serverMatches.some((m) => m.reason === "filter"))) {
    const keyword = q.toLocaleLowerCase();
    for (const file of data!.assets)
      if (file.name.toLocaleLowerCase().includes(keyword)) assetIds.add(file.noteId);
  }
  let results: Note[] = serverMatches;
  if (demoMode) {
    const folders = scope === "all" ? undefined : descendants(data!.folders, scope);
    const scoped = data!.notes.filter(
      (n) =>
        (!folders || n.section === scope || (n.folderId && folders.has(n.folderId))) &&
        (!tag || n.tags.includes(tag)) &&
        (!favorite || n.favorite) &&
        (createdDays === "all" ||
          new Date(n.createdAt).getTime() >= Date.now() - Number(createdDays) * 86400000) &&
        (days === "all" ||
          new Date(n.updatedAt).getTime() >= Date.now() - Number(days) * 86400000),
    );
    results = searchNotes(scoped, q);
    const found = new Set(results.map((n) => n.id));
    for (const n of scoped)
      if (assetIds.has(n.id) && !found.has(n.id)) {
        results.push(n);
        found.add(n.id);
      }
    if (sort === "time")
      results.sort((a, b) => b.updatedAt.localeCompare(a.updatedAt));
  }
  if (invalid)
    return (
      <section className="content-panel glass search-page">
        <p role="alert">原搜索条件暂不可用，未扩大范围。</p>
        <code>{params.toString()}</code>
        <button className="secondary" onClick={() => setParams({ q })}>
          只保留关键词
        </button>
      </section>
    );
  return (
    <section className="content-panel glass search-page">
      <PageHead
        kicker=""
        title="搜索笔记"
        action={
          <button
            className="text-button"
            onClick={() =>
              navigate(
                "/assistant" +
                  (input.trim()
                    ? "?q=" + encodeURIComponent(input.trim())
                    : ""),
              )
            }
          >
            <Icon name="spark" /> AI 问答
          </button>
        }
      />
      {searchError && (
        <p role="alert">
          {searchError} <button onClick={() => load()}>重新查询</button>
        </p>
      )}
      <form
        className="search-form"
        onSubmit={(e) => {
          e.preventDefault();
          if (composing) return;
          setQuery(input);
          saveRecent(input);
        }}
      >
        <Icon name="search" />
        <input
          aria-label="关键词"
          ref={keyword}
          onKeyDown={(e) => {
            if (
              e.nativeEvent.isComposing ||
              composing ||
              searching ||
              input !== q ||
              e.key !== "ArrowDown"
            )
              return;
            const first = e.currentTarget
              .closest(".search-page")
              ?.querySelector<HTMLButtonElement>(".result-row");
            if (first) {
              e.preventDefault();
              first.focus({ preventScroll: true });
              first.scrollIntoView({ block: "nearest" });
            }
          }}
          type="search"
          autoFocus
          placeholder="搜索标题、正文或附件文件名"
          value={input}
          onCompositionStart={() => setComposing(true)}
          onCompositionEnd={() => setComposing(false)}
          onChange={(e) => setInput(e.target.value)}
        />
        <button className="primary">搜索</button>
      </form>
      <div className="search-options">
        <button
          className="text-button"
          aria-controls="search-filters"
          aria-expanded={expanded}
          onClick={() => setExpanded(!expanded)}
        >
          {expanded ? "收起筛选" : "筛选与排序"}
          {filterCount ? " · " + filterCount : ""}
          <Icon name={expanded ? "close" : "filter"} />
        </button>
        {filterCount > 0 && (
          <button
            className="text-button"
            onClick={() => setParams({ q: input }, { replace: true })}
          >
            重置筛选
          </button>
        )}
      </div>
      <div id="search-filters" hidden={!expanded}>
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
        {!demoMode && (
          <label>
            <input
              type="checkbox"
              checked={titleOnly}
              onChange={(e) => filter("title", e.target.checked ? "1" : "0")}
            />
            只查标题
          </label>
        )}
        <label>
          <input
            type="checkbox"
            checked={record}
            onChange={(e) => {
              setRecord(e.target.checked);
              try {
                localStorage.setItem(
                  "gulunote.searches.off",
                  e.target.checked ? "0" : "1",
                );
              } catch {}
            }}
          />
          记录最近搜索
        </label>
      </div>
      {!q && recent.length > 0 && (
        <div className="recent-searches">
          <span>最近搜索</span>
          {recent.map((t) => (
            <button className="tag" key={t} onClick={() => setQuery(t)}>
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
      <p className="inline-note" role="status">
        {searching
          ? "正在查找…"
          : searchError
            ? "查询未完成，请重试。"
            : `已加载 ${results.length} 篇笔记。`}
      </p>
      <div
        className="search-results"
        onKeyDown={(e) => moveNoteFocus(e, ".result-row", keyword.current)}
      >
        {results.slice(0, demoMode ? limit : undefined).map((n) => {
          const match = byId.get(n.id),
            file =
              match?.reason === "attachment" ? match.attachments[0] : undefined;
          const text = plainText(
            previewText(n.bodyLoaded === false ? n.excerpt || "" : n.body),
          )
            .replace(/\s+/g, " ")
            .trim();
          const meta = [n.favorite && "★ 收藏", ...n.tags]
            .filter(Boolean)
            .join(" · ");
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
                const dest = new URLSearchParams({
                  highlight: match?.highlight || (match ? "" : q),
                  rev: String(n.revision),
                });
                if (file) dest.set("asset", file.asset_id);
                navigate("/notes/" + n.id + "?" + dest);
              }}
            >
              <h2>
                <Highlight text={n.title} query={q} />
              </h2>
              <small>
                {match?.path ||
                  folderPath(data!.folders, n.folderId, n.section)}{" "}
                · {relativeTime(n.updatedAt)}
              </small>
              {meta && <small>{meta}</small>}
              <p>
                <Highlight text={snippet} query={q} />
              </p>
              {match && match.reason !== "filter" ? (
                <small>
                  {
                    (
                      {
                        title: "标题匹配",
                        body: "正文匹配",
                        attachment: "附件名称匹配",
                      } as Record<string, string>
                    )[match.reason]
                  }
                </small>
              ) : (
                assetIds.has(n.id) && <small>匹配附件文件名</small>
              )}
            </button>
          );
        })}
        {!searching && !searchError && !results.length && (
          <Empty
            action={
              <button
                className="secondary"
                onClick={() => {
                  if (!filterCount) setInput("");
                  setParams({ q: filterCount ? input : "" }, { replace: true });
                }}
              >
                {filterCount ? "清空筛选" : "清空关键词"}
              </button>
            }
          >
            没有找到符合条件的笔记，请检查关键词或放宽范围。
          </Empty>
        )}
      </div>
      {next && !searchError && (
        <button
          className="text-button"
          disabled={searching}
          onClick={() => load(next)}
        >
          加载更多
        </button>
      )}
      {demoMode && results.length > limit && (
        <button className="text-button" onClick={() => setLimit(limit + 30)}>
          加载更多
        </button>
      )}
    </section>
  );
}

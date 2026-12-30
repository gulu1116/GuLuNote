import { secondaryButton } from "../components/buttons";
import { checkbox } from "../components/options";
import {
  listCollections,
  matchNotes,
  requireCollection,
} from "../data/collections";
import { withoutExisting } from "../lib/group-by";
import { readDenied, isNetworkError } from "../lib/network-errors";
import { useCallback, useEffect, useLayoutEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useLibrary } from "../data/context";
import { api, libraryScope, getLibraryEpoch } from "../data/session";
import { useAccessView } from "../hooks/access-view";
import { beginCardRead, cachedCards, saveCards } from "../lib/knowledge-cache";
import { type KnowledgeCard } from "../lib/knowledge";
import { SmartCollections, type CollectionDraft } from "../components/SmartCollections";
import { ProjectCard } from "../components/ProjectCard";
import { KnowledgeCardView } from "../components/KnowledgeCardView";
import { PageHead, ErrorMessage } from "../components/Primitives";
import { demoMode } from "../data/repository";
// A rejected cache key stays blocked across component remounts.
const denied = new Set<string>();
export function Knowledge() {
  const { data } = useLibrary();
  const [params, setParams] = useSearchParams();
  const tab =
    params.get("tab") || (params.has("project") ? "project" : "collections");
  const [cards, setCards] = useState<KnowledgeCard[]>([]),
    [due, setDue] = useState(true),
    [next, setNext] = useState<number | null>(null),
    [error, setError] = useState(""),
    [offline, setOffline] = useState(false),
    [updating, setUpdating] = useState<KnowledgeCard>();
  const drafts = useMemo(() => new Map<string, CollectionDraft>(), [tab]);
  const target = params.get("collection");
  const cache = "gulunote.cards." + getLibraryEpoch() + "." + tab + "." + due;
  const { current: currentView } = useAccessView(cache);
  const view = useMemo(() => ({ read: 0, selection: 0 }), [currentView]);
  const load = useCallback(
    async (offset = 0) => {
      if (demoMode || tab === "collections" || !currentView()) return;
      const id = ++view.read;
      const current = () => id === view.read && currentView();
      try {
        const finishRead = beginCardRead(getLibraryEpoch());
        const r = await api(
          `/ai/cards?${tab === "review" ? "include_summary=true" : `kind=${tab}`}&due=${tab === "study" && due}&offset=${offset}`,
        );
        if (
          !current() ||
          !Array.isArray(r.items) ||
          (!offset && !r.items.length && r.next_offset !== null)
        )
          return;
        const items = finishRead(r.items);
        setCards((old) =>
          offset ? [...withoutExisting(old, items), ...items] : items,
        );
        setNext(r.next_offset);
        setOffline(false);
        setError("");
        if (!offset) {
          try {
            if (saveCards(cache, items)) denied.delete(cache);
          } catch {
            /* Cached reading is optional; online data remains available. */
          }
        }
      } catch (e) {
        if (!current()) return;
        if (readDenied(e)) {
          view.selection++;
          denied.add(cache);
          try {
            localStorage.removeItem(cache);
          } catch {
            // Keep blocking offline reads on this page if storage is disabled.
          }
          setCards([]);
          setUpdating(undefined);
          setNext(null);
          setOffline(false);
          setError((e as Error).message);
          return;
        }
        if (!offset && isNetworkError(e)) {
          try {
            setCards(denied.has(cache) ? [] : cachedCards(cache, data!));
          } catch {
            setCards([]);
          }
        }
        setOffline(isNetworkError(e) && !denied.has(cache));
        setError((e as Error).message);
      }
    },
    [view, data],
  );
  useLayoutEffect(() => {
    setCards([]);
    setUpdating(undefined);
    setNext(null);
    return () => { view.selection++; };
  }, [view]);
  useEffect(() => {
    void load();
    const refreshOnFocus = () => void load();
    window.addEventListener("focus", refreshOnFocus);
    return () => {
      view.read++;
      window.removeEventListener("focus", refreshOnFocus);
    };
  }, [load]);
  const regenerate = async (c: KnowledgeCard) => {
    if (!currentView()) return;
    const selection = ++view.selection;
    const current = () => currentView() && selection === view.selection;
    try {
      const ref = c.payload.scope_ref;
      const draft = { ...c, scope_json: { ...c.scope_json } };
      if (ref?.collection) {
        const all = await listCollections();
        if (!current()) return;
        const chosen = requireCollection(
          all,
          ref.collection,
          "原合集已删除，请重新选择范围",
        );
        const matched = await matchNotes(chosen.filters_json);
        if (!current()) return;
        if (!matched.note_ids.length) throw Error("合集当前没有匹配笔记");
        draft.scope_json = {
          kind: "selected_notes",
          note_ids: matched.note_ids,
          collection_id: chosen.id,
        };
      }
      setUpdating(draft);
      setError("");
    } catch (e) {
      if (current()) setError((e as Error).message);
    }
  };
  const filtered =
    tab === "review" ? cards.filter((c) => c.state !== "current") : cards;
  const projectId = params.get("project");
  return (
    <section className="content-panel knowledge-page">
      <PageHead kicker="" title="知识与回顾" />
      <div className="action-row" aria-label="知识视图">
        {[
          ["collections", "智能合集"],
          ["project", "项目接续"],
          ["study", "学习回顾"],
          ["review", "待复核"],
        ].map(([key, label]) => (
          <button
            className="secondary"
            aria-pressed={tab === key}
            key={key}
            onClick={() => setParams({ tab: key })}
          >
            {label}
          </button>
        ))}
      </div>
      {demoMode ? (
        <p>这些功能需要连接本机服务；演示模式可继续使用普通笔记。</p>
      ) : (
        <>
          {tab === "collections" ? (
            <SmartCollections
              key={JSON.stringify([libraryScope(), target])}
              target={target}
              drafts={drafts}
              onCardSaved={() => setParams({ tab: "project" })}
            />
          ) : (
            <>
              {tab === "study" && (
                <label className="checkline">
                  {checkbox(due, setDue)}
                  只看今天需要回顾的卡片
                </label>
              )}
              <ErrorMessage message={error} retry={() => void load()} />
              {offline && (
                <p role="status">
                  正在显示此浏览器最近缓存的卡片，可能不完整。联网后可重新核对来源并修改。
                </p>
              )}
              {tab === "project" && projectId && (
                <ProjectCard
                  key={projectId}
                  scope={{
                    kind: "folder",
                    folder_id: projectId,
                  }}
                  scopeRef={{ folder: projectId }}
                  title={
                    (data!.folders.find((f) => f.id === projectId)?.name ||
                      "当前目录") + " · 接续"
                  }
                  onSaved={() => void load()}
                />
              )}
              {updating && (
                <ProjectCard
                  key={updating.id}
                  card={updating}
                  scope={updating.scope_json}
                  scopeRef={updating.payload.scope_ref || {}}
                  title={updating.title}
                  onSaved={() => {
                    if (!currentView()) return;
                    setUpdating((active) =>
                      active === updating ? undefined : active,
                    );
                    void load();
                  }}
                />
              )}
              {!filtered.length && !projectId && !error && (
                <div className="knowledge-blank">
                  {tab === "review" ? (
                    <p>当前页面没有需要复核的卡片。</p>
                  ) : tab === "study" ? (
                    <>
                      <p>
                        {due
                          ? "今天没有到期的学习卡。"
                          : "可以从笔记助手生成学习卡。"}
                      </p>
                      {due ? (
                        secondaryButton("查看全部学习卡", () => setDue(false))
                      ) : (
                        <Link to="/library">选择笔记</Link>
                      )}
                    </>
                  ) : (
                    <>
                      <p>从项目目录或智能合集创建接续卡，记录进展和下一步。</p>
                      <Link to="/knowledge">打开智能合集</Link>
                    </>
                  )}
                </div>
              )}
              {filtered.map((c) => (
                <KnowledgeCardView
                  key={c.id}
                  card={c}
                  offline={offline}
                  onRefresh={load}
                  onRegenerate={(c) => void regenerate(c)}
                />
              ))}
              {next !== null &&
                secondaryButton("加载更多卡片", () => void load(next), offline)}
            </>
          )}
        </>
      )}
    </section>
  );
}

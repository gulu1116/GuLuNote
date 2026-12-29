import { readDenied, isNetworkError } from "../lib/network-errors";
import { useCallback, useEffect, useState, useRef } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useLibrary } from "../data/context";
import { api, getLibraryEpoch, write, recoveryScope } from "../data/session";
import { beginCardRead, cachedCards, saveCards } from "../lib/knowledge-cache";
import { type KnowledgeCard } from "../lib/knowledge";
import { SmartCollections } from "../components/SmartCollections";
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
    [updating, setUpdating] = useState<KnowledgeCard>(),
    [scope, setScope] = useState<Record<string, unknown>>();
  const cache = "gulunote.cards." + getLibraryEpoch() + "." + tab + "." + due;
  const sequence = useRef(0);
  const access = recoveryScope();
  const load = useCallback(
    async (offset = 0) => {
      if (demoMode || tab === "collections") return;
      const id = ++sequence.current;
      const current = () =>
        id === sequence.current && access === recoveryScope();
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
        setCards((old) => {
          if (!offset) return items;
          const ids = new Set(items.map((c) => c.id));
          return [...old.filter((c) => !ids.has(c.id)), ...items];
        });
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
          denied.add(cache);
          try {
            localStorage.removeItem(cache);
          } catch {
            // Keep blocking offline reads on this page if storage is disabled.
          }
          setCards([]);
          setUpdating(undefined);
          setScope(undefined);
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
    [access, tab, due, cache, data],
  );
  useEffect(() => {
    setCards([]);
    setUpdating(undefined);
    setScope(undefined);
    setNext(null);
  }, [cache, access]);
  useEffect(() => {
    void load();
    return () => {
      sequence.current++;
    };
  }, [load]);
  useEffect(() => {
    const refreshOnFocus = () => void load();
    window.addEventListener("focus", refreshOnFocus);
    return () => window.removeEventListener("focus", refreshOnFocus);
  }, [load]);
  const refresh = async () => {
    await load();
  };
  const regenerate = async (c: KnowledgeCard) => {
    try {
      const ref = c.payload.scope_ref;
      if (ref?.collection) {
        const all = await api("/ai/collections");
        const chosen = all.items.find((x: any) => x.id === ref.collection);
        if (!chosen) throw Error("原合集已删除，请重新选择范围");
        const matched = await write("/ai/collections/preview", {
          filters: chosen.filters_json,
        });
        if (!matched.note_ids.length) throw Error("合集当前没有匹配笔记");
        setScope({
          kind: "selected_notes",
          note_ids: matched.note_ids,
          collection_id: chosen.id,
        });
      } else setScope({ ...c.scope_json });
      setUpdating(c);
      setError("");
    } catch (e) {
      setError((e as Error).message);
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
              onCardSaved={() => setParams({ tab: "project" })}
            />
          ) : (
            <>
              {tab === "study" && (
                <label className="checkline">
                  <input
                    type="checkbox"
                    checked={due}
                    onChange={(e) => setDue(e.target.checked)}
                  />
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
              {updating && scope && (
                <ProjectCard
                  key={updating.id}
                  card={updating}
                  scope={scope}
                  scopeRef={updating.payload.scope_ref || {}}
                  title={updating.title}
                  onSaved={() => {
                    setUpdating(undefined);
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
                        <button
                          className="secondary"
                          onClick={() => setDue(false)}
                        >
                          查看全部学习卡
                        </button>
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
                  onRefresh={refresh}
                  onRegenerate={(c) => void regenerate(c)}
                />
              ))}
              {next !== null && (
                <button
                  className="secondary"
                  disabled={offline}
                  onClick={() => void load(next)}
                >
                  加载更多卡片
                </button>
              )}
            </>
          )}
        </>
      )}
    </section>
  );
}

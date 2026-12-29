import { useEffect, useRef, useState } from "react";
import {
  Link,
  useLocation,
  useNavigate,
  useSearchParams,
} from "react-router-dom";
import { capabilities, recoveryScope } from "../data/session";
import { organizeNotes } from "../data/organization";
import {
  useOrganizationBatches,
  useOrganizationNotes,
} from "../hooks/organization";
import { type Provider, providerReady } from "../lib/providers";
import { analysisNotice } from "../lib/analysis";
import { OrganizationHistory } from "../components/OrganizationHistory";
import { OrganizationReview } from "../components/OrganizationReview";
import { ProviderChoice } from "../components/ProviderChoice";
import { PageHead, ErrorMessage, Icon } from "../components/Primitives";

function Selection({
  ids,
  limit,
  disabled,
  busy,
  submit,
  stop,
}: {
  ids: string[];
  limit?: number;
  disabled: boolean;
  busy: string;
  submit: (selected: string[]) => void;
  stop: () => void;
}) {
  const { notes, error } = useOrganizationNotes(ids);
  const [excluded, exclude] = useState<Set<string>>(() => new Set());
  const [search, filter] = useState("");
  const visible = ids.filter((id) =>
    (notes.get(id)?.title ?? "")
      .toLowerCase()
      .includes(search.trim().toLowerCase()),
  );
  const selected = ids.filter((id) => !excluded.has(id));
  const all = visible.every((id) => !excluded.has(id));
  function toggle(ids: string[], checked: boolean) {
    exclude((old) => {
      const next = new Set(old);
      for (const id of ids)
        if (checked) next.delete(id);
        else next.add(id);
      return next;
    });
  }
  const count = limit ? Math.ceil(selected.length / limit) : 0;
  return (
    <>
      <div className="organize-tools">
        <h2>已选 {selected.length} 篇笔记</h2>
        {count > 1 && (
          <span className="inline-note">自动分为 {count} 批，一次确认</span>
        )}
      </div>
      {ids.length > 1 && (
        <div className="organize-tools">
          <input
            className="form-input"
            type="search"
            aria-label="筛选已选笔记"
            placeholder="搜索笔记标题"
            value={search}
            onChange={(e) => filter(e.target.value)}
          />
          <button
            className="text-button"
            disabled={!!busy || !visible.length}
            onClick={() => toggle(visible, !all)}
          >
            {all ? "取消全选" : "全选"}
            {search.trim() ? "匹配项" : ""}
          </button>
        </div>
      )}
      <ul className="organize-selected">
        {visible.map((id) => (
          <li key={id}>
            <label>
              <input
                type="checkbox"
                checked={!excluded.has(id)}
                disabled={!!busy}
                onChange={(e) => toggle([id], e.target.checked)}
              />
              {notes.get(id)?.title || "暂未读取标题"}
            </label>
            <Link to={"/notes/" + id}>查看笔记</Link>
          </li>
        ))}
        {!visible.length && <li>没有匹配的笔记。</li>}
      </ul>
      <ErrorMessage message={error} />
      <div className="organize-actions">
        {busy && (
          <button className="text-button" onClick={stop}>
            停止后续提交
          </button>
        )}
        <button
          className="primary"
          disabled={disabled || !!busy || !selected.length || !limit}
          onClick={() => submit(selected)}
        >
          {busy || "生成整理建议"}
        </button>
      </div>
    </>
  );
}

export function Organize() {
  const location = useLocation();
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const enabled = !!capabilities()?.ai;
  const scope = recoveryScope();
  const saved = location.state?.organize;
  // 列表多选通过历史条目传递，避免几百个笔记编号占满网址。兼容旧收藏链接。
  const ids = [
    ...new Set<string>(
      saved?.scope === scope
        ? saved.ids
        : (params.get("notes") || "").split(",").filter(Boolean),
    ),
  ];
  const batchKey = params.get("batch") || "";
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [provider, setProvider] = useState<Provider>();
  const {
    history,
    items,
    error: loadError,
    refresh,
  } = useOrganizationBatches(batchKey, !!busy);
  const current = useRef<AbortController | null>(null);
  useEffect(() => {
    const leave = () => {
      current.current?.abort();
      current.current = null;
    };
    function back() {
      leave();
      setBusy("");
      setError("");
    }
    window.addEventListener("popstate", back);
    return () => {
      window.removeEventListener("popstate", back);
      leave();
    };
  }, []);
  const active = !!batchKey || !!ids.length;
  const ready = enabled && providerReady(provider, false);
  async function create(selected: string[]) {
    if (!ready || !provider || current.current || !history) return;
    const attempt = new AbortController();
    current.current = attempt;
    // 部分批次完成后继续，保留已收到的批次。单篇重新分析则另开一条记录。
    const batches = ids.length && batchKey ? batchKey.split(",") : [];
    let remaining = selected;
    setError("");
    try {
      await organizeNotes(
        selected,
        history.batch_limit,
        provider,
        attempt.signal,
        setBusy,
        (id, submitted) => {
          if (current.current !== attempt) return;
          batches.push(id);
          remaining = remaining.slice(submitted.length);
          navigate("/organize?batch=" + batches.join(","), {
            replace: !!ids.length || batches.length > 1,
            state: remaining.length
              ? { organize: { ids: remaining, scope } }
              : null,
          });
        },
      );
    } catch (e) {
      if (current.current === attempt && (e as Error).name !== "AbortError")
        setError(
          (remaining.length < selected.length
            ? `已提交 ${selected.length - remaining.length} 篇，请继续处理剩余 ${remaining.length} 篇。 `
            : "") + (e as Error).message,
        );
    } finally {
      if (current.current === attempt) {
        current.current = null;
        setBusy("");
      }
    }
  }
  return (
    <section className="content-panel organize-page">
      <PageHead
        kicker=""
        title="整理笔记"
        action={
          active ? (
            <button
              className="text-button"
              disabled={!!busy}
              onClick={() => {
                setError("");
                navigate("/organize");
              }}
            >
              <Icon name="history" />
              整理记录
            </button>
          ) : (
            <Link className="text-button" to="/settings/ai?tab=rules">
              <Icon name="settings" />
              自动整理规则
            </Link>
          )
        }
      />
      {!enabled && (
        <p>
          AI 调用已关闭。
          <Link to="/settings/features?feature=ai">前往开启</Link>
        </p>
      )}
      {!active && (
        <div className="organize-start">
          <div>
            <h2>选择要整理的笔记</h2>
            <p>
              可以多选或全选，系统会自动分批。先查看建议，再决定移动到哪里、添加哪些标签。
            </p>
          </div>
          <div className="action-row">
            <Link className="primary" to="/inbox?select=organize">
              <Icon name="inbox" />
              从待整理选择
            </Link>
            <Link className="secondary" to="/library?select=organize">
              全部笔记
            </Link>
          </div>
        </div>
      )}
      {enabled && active && (
        <>
          <ProviderChoice
            onSelect={setProvider}
            needsAgent={false}
            disabled={!!busy}
          />
          <p className="inline-note">{analysisNotice}</p>
          {!ready && (
            <p className="inline-note">
              请选择已通过连接测试的模型。
              <Link to="/settings/ai">配置服务</Link>
            </p>
          )}
        </>
      )}
      <ErrorMessage message={loadError} retry={refresh} />
      <ErrorMessage message={error} />
      {!!ids.length && (
        <Selection
          key={location.key}
          ids={ids}
          limit={history?.batch_limit}
          disabled={!ready}
          busy={busy}
          submit={create}
          stop={() => current.current?.abort()}
        />
      )}
      {!!batchKey && !ids.length && busy && <p role="status">{busy}</p>}
      {!!batchKey && !busy && !items.length && !loadError && (
        <p role="status">正在读取整理建议…</p>
      )}
      {!!batchKey && !busy && (
        <OrganizationReview
          key={batchKey}
          items={items}
          enabled={enabled}
          canRetry={ready && !ids.length}
          retry={create}
          refresh={refresh}
        />
      )}
      {!active && (
        <>
          {!!history?.items.length && (
            <section>
              <h2>最近的整理批次</h2>
              {history.items.map((item) => (
                <Link
                  className="organize-history-link"
                  key={item.id}
                  to={"/organize?batch=" + item.id}
                >
                  <span>{item.first_title || "查看整理建议"}</span>
                  <small>
                    {item.count} 篇 ·{" "}
                    {new Date(item.created_at).toLocaleString("zh-CN")}
                  </small>
                  <Icon name="arrow" />
                </Link>
              ))}
            </section>
          )}
          <OrganizationHistory />
        </>
      )}
    </section>
  );
}

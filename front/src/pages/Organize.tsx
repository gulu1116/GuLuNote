import { Link } from "react-router-dom";
import { useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useLibrary } from "../data/context";
import { api, write, submitAI, capabilities } from "../data/server";
import { type Provider, providerReady, aiPhase } from "../lib/providers";
import { type AnalysisResult, applyAnalysis } from "../lib/analysis";
import { aiErrorMessage } from "../lib/ai-errors";
import {
  AnalysisOptions,
  type AnalysisSelection,
} from "../components/AnalysisOptions";
import { OrganizationHistory } from "../components/OrganizationHistory";
import { ProviderChoice } from "../components/ProviderChoice";
import { PageHead, ErrorMessage } from "../components/Primitives";

type Item = {
  note_id: string;
  title: string;
  request_id: string;
  result: AnalysisResult;
};
type Batch = { id: string; items: Item[]; created_at: string };
type Previous = { id: string; count: number; created_at: string };
const running = (item: Item) =>
  ["queued", "generating"].includes(item.result.state);

export function Organize() {
  const { data, reload } = useLibrary();
  const [params, setParams] = useSearchParams();
  const batchId = params.get("batch");
  const enabled = capabilities()?.ai;
  const ids = (params.get("notes") || "").split(",").filter(Boolean);
  const [provider, setProvider] = useState<Provider>();
  const [batch, setBatch] = useState<Batch | null>(null);
  const [previous, setPrevious] = useState<Previous[]>([]);
  const [choices, setChoices] = useState<Record<string, AnalysisSelection>>({});
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const load = async () => {
    setError("");
    if (batchId)
      setBatch(await api<Batch>(`/ai/organization/batches/${batchId}`));
    setPrevious(
      (await api<{ items: Previous[] }>("/ai/organization/batches")).items,
    );
  };
  useEffect(() => {
    setError("");
    setBatch(null);
    setChoices({});
    setErrors({});
    setMessage("");
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      try {
        const history = await api<{ items: Previous[] }>(
          "/ai/organization/batches",
        );
        if (active) setPrevious(history.items);
        if (batchId) {
          const next = await api<Batch>(`/ai/organization/batches/${batchId}`);
          if (active) {
            setBatch(next);
            setError("");
          }
          if (active && next.items.some(running))
            timer = setTimeout(poll, 1500);
        }
      } catch (e) {
        if (active) setError((e as Error).message);
      }
    };
    const update = () => void load().catch((e) => setError(e.message));
    window.addEventListener("gulunote:organization", update);
    void poll();
    return () => {
      window.removeEventListener("gulunote:organization", update);
      active = false;
      clearTimeout(timer);
    };
  }, [batchId]);
  const create = async (noteIds = ids) => {
    if (!enabled || !provider || !noteIds.length || busy) return;
    setBusy(true);
    setError("");
    try {
      const key = `gulunote.batch.${provider.id}.${provider.revision}.${noteIds.join(",")}`;
      const result = await submitAI(
        key,
        {
          note_ids: noteIds,
          provider_id: provider.id,
          expected_provider_revision: String(provider.revision),
        },
        "/ai/organization/batches",
      );
      setParams({ batch: result.id });
    } catch (e) {
      if ((e as Error).name === "PreviewCancelled") return;
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const pending =
    batch?.items.filter((item) => {
      const choice = choices[item.request_id];
      return (
        item.result.state === "completed" &&
        item.result.analysis?.state === "completed" &&
        choice &&
        (choice.folder || choice.tags.length)
      );
    }) || [];
  const apply = async () => {
    setBusy(true);
    setMessage("");
    let succeeded = 0,
      failed = 0;
    for (const item of pending) {
      const choice = choices[item.request_id];
      try {
        await applyAnalysis(item.result, choice.folder, choice.tags);
        succeeded++;
        setErrors((old) => ({ ...old, [item.request_id]: "" }));
      } catch (e) {
        failed++;
        setErrors((old) => ({
          ...old,
          [item.request_id]: (e as Error).message,
        }));
      }
    }
    try {
      await reload();
      await load();
    } catch (e) {
      setError((e as Error).message);
    }
    setMessage(
      `已应用 ${succeeded} 篇，失败 ${failed} 篇。失败项保留，可单独调整后重试。`,
    );
    setBusy(false);
  };
  return (
    <section className="content-panel organize-page">
      <PageHead
        kicker=""
        title="整理笔记"
        description="先查看建议，再选择位置和标签。应用后的每次变化都有记录，可以撤销。"
      />
      {!enabled && (
        <p>
          AI 调用已关闭。
          <Link to="/settings/features?feature=ai">前往开启</Link>
        </p>
      )}
      {enabled && (!!ids.length || !!batchId) && (
        <ProviderChoice onSelect={setProvider} needsAgent={false} />
      )}
      <ErrorMessage
        message={error}
        retry={() => void load().catch((e) => setError(e.message))}
      />
      {!batchId && !!ids.length && (
        <>
          <p>已选 {ids.length} 篇笔记，每批最多 20 篇。</p>
          {ids.map((id) => (
            <p key={id}>
              {data!.notes.find((n) => n.id === id)?.title || "笔记已不可用"}
            </p>
          ))}
          {enabled && !providerReady(provider, false) && (
            <p className="inline-note">
              请先选择模型并通过连接测试。
              <Link to="/settings/ai">配置服务</Link>
            </p>
          )}
          <button
            className="primary"
            disabled={
              busy ||
              !enabled ||
              !ids.length ||
              ids.length > 20 ||
              !providerReady(provider, false)
            }
            onClick={() => void create()}
          >
            {busy ? "正在提交" : "生成整理建议"}
          </button>
        </>
      )}
      {batch && (
        <>
          <p role="status">
            本批 {batch.items.length} 篇 · 处理中{" "}
            {batch.items.filter(running).length} 篇 · 已应用{" "}
            {
              batch.items.filter((i) => i.result.analysis?.state === "applied")
                .length
            }{" "}
            篇
          </p>
          {batch.items.map((item) => {
            const note = data!.notes.find((n) => n.id === item.note_id);
            const ready =
              item.result.state === "completed" &&
              item.result.analysis?.state === "completed";
            const choice = choices[item.request_id] || { folder: "", tags: [] };
            return (
              <details
                className="organization-item"
                key={item.request_id}
                open={ready || !!errors[item.request_id]}
              >
                <summary>
                  <a href={`/notes/${item.note_id}`}>{item.title}</a> ·{" "}
                  {running(item)
                    ? aiPhase(item.result.phase)
                    : item.result.analysis?.state === "applied"
                      ? "已应用"
                      : item.result.analysis?.state === "reverted"
                        ? "已撤销，需要重新分析"
                        : item.result.state === "completed"
                          ? "建议已生成"
                          : "处理未完成"}
                </summary>
                <ErrorMessage message={errors[item.request_id]} />
                {enabled &&
                  (errors[item.request_id] ||
                    item.result.analysis?.state === "reverted") && (
                    <button
                      className="secondary"
                      disabled={busy || !providerReady(provider, false)}
                      onClick={() => void create([item.note_id])}
                    >
                      重新分析这篇
                    </button>
                  )}
                {ready && !note && (
                  <p className="inline-note">
                    当前列表没有这篇笔记。打开来源笔记可核对最新内容及建议。
                  </p>
                )}
                {ready && note ? (
                  <AnalysisOptions
                    result={item.result}
                    note={note}
                    value={choice}
                    disabled={busy}
                    onChange={(value) =>
                      setChoices((old) => ({
                        ...old,
                        [item.request_id]: value,
                      }))
                    }
                  />
                ) : (
                  !running(item) &&
                  item.result.state !== "completed" && (
                    <>
                      <p role="alert">
                        {aiErrorMessage(item.result.error || item.result.state)}
                      </p>
                      <button
                        className="secondary"
                        disabled={
                          busy || !enabled || !providerReady(provider, false)
                        }
                        onClick={() => void create([item.note_id])}
                      >
                        重新分析这篇
                      </button>
                    </>
                  )
                )}
              </details>
            );
          })}
          <button
            className="primary"
            disabled={busy || !enabled || !pending.length}
            onClick={() => void apply()}
          >
            {busy ? "正在应用" : `应用选中的 ${pending.length} 篇建议`}
          </button>
          {!!batch.items.filter(running).length && (
            <button
              className="secondary"
              disabled={busy}
              onClick={async () => {
                setBusy(true);
                try {
                  for (const item of batch.items.filter(running))
                    await write(`/ai/requests/${item.request_id}/cancel`);
                  await load();
                } catch (e) {
                  setError((e as Error).message);
                } finally {
                  setBusy(false);
                }
              }}
            >
              停止本批分析
            </button>
          )}
          {message && <p role="status">{message}</p>}
        </>
      )}
      {!batchId && !ids.length && (
        <p>
          在待整理或其他笔记列表中选择笔记，即可生成归类建议。
          <Link to="/inbox">打开待整理</Link> ·{" "}
          <Link to="/settings/ai?tab=rules">自动整理规则</Link>
        </p>
      )}
      <OrganizationHistory />
      {!!previous.length && (
        <section>
          <h3>最近的整理批次</h3>
          {previous.map((item) => (
            <p key={item.id}>
              <button
                className="text-button"
                onClick={() => setParams({ batch: item.id })}
              >
                {new Date(item.created_at).toLocaleString("zh-CN")} ·{" "}
                {item.count} 篇
              </button>
            </p>
          ))}
        </section>
      )}
    </section>
  );
}

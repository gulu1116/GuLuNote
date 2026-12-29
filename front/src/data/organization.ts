import type { AnalysisResult } from "../lib/analysis";
import type { Provider } from "../lib/providers";
import type { SelectionDraft } from "../hooks/analysis-selection";
import { confirmScope } from "../lib/scope-preview";
import { prepareAI } from "./server";
import { recoveryScope } from "./session";

export const batchesPath = "/ai/organization/batches";
export type OrganizationItem = {
  note_id: string;
  title: string;
  request_id: string;
  result: AnalysisResult;
  draft?: SelectionDraft | null;
};
export type Batch = {
  id: string;
  items: OrganizationItem[];
  created_at: string;
};
export type BatchHistory = {
  batch_limit: number;
  items: {
    id: string;
    count: number;
    created_at: string;
    first_title: string;
  }[];
};

export function organizationState({ result }: OrganizationItem) {
  if (result.state === "queued" || result.state === "generating")
    return "running";
  if (result.analysis?.state === "applied") return "applied";
  if (
    result.state === "completed" &&
    result.analysis?.state === "completed" &&
    result.result_json
  )
    return "ready";
  return "retry";
}

export function splitNotes(ids: string[], limit: number) {
  if (!Number.isSafeInteger(limit) || limit < 1)
    throw Error("无法读取整理服务的每批篇数，请刷新重试。");
  const unique = [...new Set(ids.filter(Boolean))];
  const chunks: string[][] = [];
  for (let i = 0; i < unique.length; i += limit)
    chunks.push(unique.slice(i, i + limit));
  return chunks;
}

// 每批都有独立的服务端预览与操作号。核对前不发模型请求，收到回执才推进。
export async function organizeNotes(
  ids: string[],
  limit: number,
  provider: Provider,
  signal: AbortSignal,
  progress: (message: string) => void,
  received: (batch: string, notes: string[]) => void,
) {
  const scope = recoveryScope();
  function checkScope() {
    if (scope !== recoveryScope())
      throw Error("资料库或权限已变化，请重新选择笔记。");
  }
  const chunks = splitNotes(ids, limit);
  const requests = [];
  for (const notes of chunks) {
    if (signal.aborted) return;
    checkScope();
    progress(`准备资料 · ${requests.length + 1} / ${chunks.length} 批`);
    const key = `gulunote.batch.${provider.id}.${provider.revision}.${notes.join(",")}`;
    const request = await prepareAI(
      key,
      {
        note_ids: notes,
        provider_id: provider.id,
        expected_provider_revision: String(provider.revision),
      },
      batchesPath,
      signal,
    );
    if (request.preview && request.preview.previews.length !== notes.length)
      throw Error("预览篇数与选择不符，未发送。请重新选择。");
    requests.push(request);
  }
  if (signal.aborted) return;
  checkScope();
  const fresh = requests.flatMap((r) => (r.preview ? [r.preview] : []));
  if (fresh.length && (chunks.length > 1 || chunks[0].length > 1)) {
    const confirmed = await confirmScope(
      {
        expires: Math.min(...fresh.map((r) => r.expires)),
        previews: fresh.flatMap((r) => r.previews),
      },
      signal,
    );
    if (!confirmed) return;
  }
  for (const [index, request] of requests.entries()) {
    if (signal.aborted) return;
    checkScope();
    progress(`提交中 · ${index + 1} / ${chunks.length} 批`);
    const result = await request.send();
    // 已到达服务端的批次等待回执，停止只影响后续批次。
    checkScope();
    received(result.id, chunks[index]);
  }
}

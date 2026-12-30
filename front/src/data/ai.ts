import { aiRunning, savedProvider } from "../lib/providers";
import { aiErrorMessage } from "../lib/ai-errors";
import { ask } from "../lib/confirm";
import { answerSources, exactScope } from "../lib/question-materials";
import { sectionByCode } from "./sections";
import { state } from "./listing";
import { writeRecoverable } from "./requests";
import {
  api,
  boot,
  capabilities,
  connect,
  getLibraryEpoch,
  recoveryScope,
  write,
} from "./session";
import { uid } from "./types";

// 只为这次用户确认生成登录请求。新增服务要等本地记录落库后才有服务 ID。
export async function confirmCodexLogin(method: "browser" | "device") {
  const scope = recoveryScope(),
    version = capabilities()?.feature_state?.version;
  if (
    !(await ask({
      title: "登录 Codex",
      message:
        method === "device"
          ? "确认连接官方服务并获取本次登录的设备码？"
          : "确认连接官方服务，在新窗口中登录 Codex 账号？",
      confirm: "继续登录",
    }))
  )
    return null;
  let used = false;
  return async ({ id, revision }: { id: string; revision: string }) => {
    if (used) throw Error("请重新确认登录");
    used = true;
    await connect();
    const current = capabilities();
    if (!current?.management) throw Error("请在运行 GuLuNote 的电脑上登录");
    if (!current.ai) throw Error("AI 调用已关闭，请开启后再登录");
    if (
      !version ||
      scope !== recoveryScope() ||
      version !== current.feature_state?.version
    )
      throw Error("知识库或权限已变化，请核对后重新登录");
    return api(
      "/providers/" + encodeURIComponent(id) + "/codex/login",
      {
        method: "POST",
        headers: { "X-Confirm-Login": id },
        signal: AbortSignal.timeout(60000),
        body: JSON.stringify({
          operation_id: uid(),
          library_epoch: getLibraryEpoch(),
          expected_revision: revision,
          method,
        }),
      },
      false,
    );
  };
}

function checkQuestionAccess(access: string, featuresChanged = false) {
  if (featuresChanged || access !== recoveryScope())
    throw Error("权限已变化，请刷新并重新确认");
}

export async function waitAI(
  id: string,
  signal?: AbortSignal,
  onProgress?: (r: any) => void,
  access = recoveryScope(),
) {
  try {
    const deadline = Date.now() + 300000;
    while (Date.now() < deadline) {
      if (signal?.aborted) throw new DOMException("已取消", "AbortError");
      checkQuestionAccess(access);
      const r = await api("/ai/requests/" + id, { signal });
      checkQuestionAccess(access);
      onProgress?.(r);
      if (r.state === "completed") return r;
      if (!aiRunning(r.state))
        throw Error(aiErrorMessage(r.error || r.result_json?.error || r.state));
      await new Promise((r) => setTimeout(r, 700));
    }
    throw Error("等待模型结果超时，可稍后在后台任务查看");
  } catch (e) {
    if (signal?.aborted && access === recoveryScope())
      await write("/ai/requests/" + id + "/cancel").catch(() => {});
    throw e;
  }
}
export async function askServer(
  question: string,
  scope: string | string[],
  signal: AbortSignal,
  onProgress?: (r: any) => void,
  includeArchived = false,
  sessionId?: string,
  options: import("./types").QuestionOptions = {},
) {
  const section =
    typeof scope === "string" ? sectionByCode(boot.sections, scope) : undefined;
  const selected = Array.isArray(scope)
    ? { kind: "selected_notes", note_ids: [...new Set(scope)].sort() }
    : scope === "all"
      ? { kind: "all" }
      : section
        ? { kind: "section", section_id: section.id }
        : state.notes.some((n) => n.id === scope)
          ? { kind: "selected_notes", note_ids: [scope] }
          : { kind: "folder", folder_id: scope };
  const scopeValue = options.includeGlobal
    ? { kind: "all", include_global: true }
    : options.exactMaterials
      ? {
          ...exactScope(
            Array.isArray(scope) ? scope : [],
            options.taskIds,
            options.projectIds,
          ),
          include_archived: includeArchived,
        }
      : {
          ...selected,
          include_archived: includeArchived,
          ...(options.collectionId
            ? { collection_id: options.collectionId }
            : {}),
          ...(options.includeTasks
            ? { include_tasks: true, task_ids: options.taskIds }
            : {}),
          ...(options.pdfIds?.length
            ? { pdf_asset_ids: options.pdfIds, pdf_pages: options.pdfPages }
            : {}),
        };
  // The provider lookup can outlive a restore, sign-in or change of grants.
  const access = recoveryScope();
  const version = capabilities()?.feature_state?.version;
  const providerId = options.providerId || savedProvider();
  if (!providerId) throw Error("请先在当前页面选择服务商；未配置时到设置添加。");
  const provider = (await api("/providers")).items.find(
    (p: any) => p.id === providerId,
  );
  checkQuestionAccess(access, version !== capabilities()?.feature_state?.version);
  if (!provider) throw Error("所选服务商已删除，请重新选择");
  if (
    options.providerRevision &&
    String(provider.revision) !== options.providerRevision
  )
    throw Error("当前账号配置已变化，请刷新并开始新对话。");
  const workflow = options.workflow || "general";
  const mode = options.mode || "basic";
  const key = JSON.stringify([
    boot.library_epoch,
    providerId,
    provider.revision,
    scopeValue,
    workflow,
    mode,
  ]);
  // 只有发送时选中的会话才能接收追问。另一页的回执可能在新对话开始后才到。
  const r = await writeRecoverable(
    "/ai/questions",
    {
      question,
      workflow,
      mode,
      scope: scopeValue,
      provider_id: providerId,
      expected_provider_revision: String(provider.revision),
      ...(sessionId ? { session_id: sessionId } : {}),
    },
    key,
    { review: !!options.reviewBeforeSend, signal },
  );
  // 立即绑定回执，否则在首次轮询返回前停止回答，刷新后会丢失当前会话。
  checkQuestionAccess(access);
  onProgress?.({ id: r.request_id, session_id: r.session_id, state: r.state });
  const result = await waitAI(r.request_id, signal, onProgress, access);
  return {
    context: result.context_summary,
    requestId: result.id,
    sessionId: result.session_id,
    text: result.result_json.answer,
    mock: result.result_json.mock,
    agentSteps: result.result_json.agent_steps?.length,
    evidence: answerSources(result),
  };
}

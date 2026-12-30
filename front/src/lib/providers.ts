export type Provider = {
  id: string;
  revision: string;
  display_name: string;
  kind: string;
  endpoint: string;
  model: string;
  key_configured: boolean;
  verified: boolean;
  agent_verified?: boolean;
  last_test_status?: string;
  agent_test_status?: string;
  parameters_json: Record<string, unknown>;
};
const providerKey = "gulunote.provider";
export const providerEvent = "gulunote:providers";

export function savedProvider() {
  return localStorage.getItem(providerKey);
}

export function rememberProvider(id?: string) {
  if (id === undefined) localStorage.removeItem(providerKey);
  else localStorage.setItem(providerKey, id);
}

export function watchProviders(
  refresh: () => void,
  generation: { current: number },
) {
  refresh();
  window.addEventListener(providerEvent, refresh);
  window.addEventListener("focus", refresh);
  return () => {
    generation.current++;
    window.removeEventListener(providerEvent, refresh);
    window.removeEventListener("focus", refresh);
  };
}

export function providerReady(
  p?: Provider,
  needsAgent = !!p?.parameters_json.agent_mode,
) {
  return (
    !!p &&
    (p.kind === "mock" ||
      (!!p.model && p.verified && (!needsAgent || p.agent_verified === true)))
  );
}
export function providerStatus(
  p: Provider,
  needsAgent = !!p.parameters_json.agent_mode,
) {
  if (p.kind === "mock") return "模拟服务";
  if (!p.model) return "待选择模型";
  if (p.kind !== "codex" && !p.key_configured) return "待填写密钥";
  if (!p.verified)
    return p.last_test_status === "failed" ? "连接测试失败" : "待测试连接";
  if (needsAgent && !p.agent_verified)
    return p.agent_test_status === "failed"
      ? "知识库能力测试失败"
      : "待测试知识库能力";
  return "可提问";
}

export type AIRequest = {
  id: string;
  state: string;
  phase?: string;
  error?: string;
  created_at: string;
  apply_origin?: import("../data/operations").EditGrant;
  provider_snapshot?: { display_name: string; model: string };
};

export function aiRunning(state?: string) {
  return state === "queued" || state === "generating";
}

const phases: Record<string, string> = {
  queued: "正在排队",
  pending: "正在排队",
  running: "正在处理",
  generating: "正在生成回答",
  agent_search_notes: "正在检索笔记",
  agent_read_note: "正在读取资料",
  analysis_reading: "正在分段读取笔记",
  analysis_summarizing: "正在汇总各段分析",
  preparing: "正在准备资料",
};

export function aiPhase(phase?: string) {
  return phases[phase || ""] || "正在等待模型返回";
}

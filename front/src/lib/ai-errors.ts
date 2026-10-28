const messages: Record<string, string> = {
  CODEX_UNAVAILABLE: "Codex 授权服务未启动，请检查本机 Codex 服务。",
  CODEX_REQUEST_FAILED:
    "Codex 请求未完成，请检查官方授权、设备授权设置和网络。",
  CODEX_TIMEOUT: "Codex 请求超时，请检查账号状态后重试。",
  CODEX_BUSY: "Codex 正在处理另一项请求，请稍后重试。",
  CODEX_ALREADY_DISPATCHED: "这项请求已经发送，请查看原请求的结果。",
  CODEX_TOOL_REJECTED: "模型尝试使用未允许的能力，本次请求已停止。",
  PROVIDER_AUTH_REQUIRED: "请先在本机设置中配置 API 密钥或完成官方账号授权。",
  PROVIDER_ERROR: "模型调用失败，请检查账号、额度和模型权限。",
  PROVIDER_RATE_LIMIT: "模型额度不足或请求过于频繁，请稍后重试。",
  PROVIDER_FORMAT: "模型返回格式不符合要求，请重试。",
  AGENT_SCOPE_VIOLATION: "Agent 请求了范围外的笔记，已停止本次操作。",
  AGENT_TOOL_REJECTED: "Agent 请求了未允许的工具或参数，已停止本次操作。",
  AGENT_STEP_LIMIT: "Agent 已达到本次查阅轮数上限，请缩小问题后重试。",
  AGENT_BUDGET_EXCEEDED: "Agent 查阅资料已达到本次上限，请缩小范围后重试。",
  AI_CANCELLED: "请求已取消或输入条件已变化。",
};
export const aiErrorMessage = (code: string) => messages[code] || code;

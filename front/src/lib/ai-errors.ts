const messages: Record<string, string> = {
  "Failed to fetch": "连接中断，请确认本地服务正在运行后重试。问题已保留。",
  "Load failed": "连接中断，请确认本地服务正在运行后重试。问题已保留。",
  "NetworkError when attempting to fetch resource.":
    "连接中断，请确认本地服务正在运行后重试。问题已保留。",
  PROVIDER_UNAVAILABLE: "模型服务暂时不可用，请稍后重试。",
  PDF_INVALID:
    "PDF 无法读取，请检查文件是否完整（支持 20 MB 内的文本型 PDF）。",
  PDF_ENCRYPTED: "这份 PDF 已加密，请先在本机解密后重新上传。",
  PDF_NO_TEXT: "未提取到文字，可能是扫描件。本版暂不支持图片文字识别。",
  PDF_LIMIT: "PDF 读取达到时间或资源上限，请拆分文件后重试。",
  PDF_NOT_READY: "请先在附件区域读取 PDF 文字，再勾选提问。",
  RULE_PAUSED: "规则已暂停或修改，旧任务已停止",
  RULE_CHANGED: "规则目标或用户位置已变化，请重新核对",
  ASSET_DELETED: "附件已解绑或删除，无法继续使用这份资料。",
  NOTE_DELETED: "资料已移入回收站或已删除",
  NO_EVIDENCE: "没有可使用的资料依据",
  sources_deleted: "原始资料已删除，本次结果已失效",
  cancelled: "任务已停止",
  needs_confirmation: "任务中断，需要确认后重新发起",
  failed: "处理失败，请检查服务配置后重试",
  LEASE_EXPIRED: "服务重启或处理被中断，请查看已有结果后决定是否重试",
  NO_CHANGES: "所选目录与标签没有变化",
  UNDO_CONFLICT: "资料之后已有改动，请核对后再撤销",
  SOURCES_CHANGED: "资料已变化或不在当前范围，请重新分析",
  STALE_ANALYSIS: "笔记或目标已变化，请重新确认",
  DUPLICATE_NOTE: "同一篇笔记只能选择一条建议。",
  REVISION_CONFLICT: "笔记已有新版本，请核对后重新分析。",
  PREVIEW_CHANGED: "资料或目录已变化，请核对后重新分析。",
  EDIT_TOKEN_INVALID: "笔记授权已更新，请重新分析。",
  AUTHORIZATION_CHANGED: "资料库或权限已变化，请重新核对。",
  INVALID_INPUT: "请重新核对所选内容。",

  CODEX_UNAVAILABLE: "Codex 授权服务未启动，请检查本机 Codex 服务。",
  CODEX_REQUEST_FAILED:
    "Codex 请求未完成，请检查官方授权、设备授权设置和网络。",
  CODEX_ISOLATION_NOT_READY:
    "Windows AI 隔离组件未就绪，请使用本版安装包修复安装。",
  CODEX_CALLBACK_BUSY:
    "登录回调端口 1455 被其他程序占用，请关闭对应登录窗口后重试，或使用设备码登录。",
  CODEX_CALLBACK_UNAVAILABLE:
    "Windows 登录回调不可用，请修复安装，或使用设备码登录。",
  CODEX_TIMEOUT: "Codex 请求超时，请检查账号状态后重试。",
  CODEX_BUSY: "Codex 正在处理另一项请求，请稍后重试。",
  CODEX_ALREADY_DISPATCHED: "这项请求已经发送，请查看原请求的结果。",
  CODEX_TOOL_REJECTED: "模型尝试使用未允许的能力，本次请求已停止。",
  PROVIDER_AUTH_REQUIRED: "请先在本机设置中配置 API 密钥或完成官方账号授权。",
  PROVIDER_ERROR: "模型调用失败，请检查账号、额度和模型权限。",
  PROVIDER_RATE_LIMIT: "模型额度不足或请求过于频繁，请稍后重试。",
  PROVIDER_CONTEXT_LIMIT: "本次模型上下文过大，请缩小资料范围或开启新会话。",
  PROVIDER_FORMAT:
    "模型返回格式不符合要求。请重试，或切换到能按要求输出 JSON 的模型。",
  INVALID_CITATION:
    "模型引用了本次资料范围以外的来源。请核对资料范围后重试，或切换模型。",
  AGENT_SCOPE_VIOLATION: "Agent 请求了范围外的笔记，已停止本次操作。",
  AGENT_TOOL_REJECTED: "Agent 请求了未允许的工具或参数，已停止本次操作。",
  AGENT_STEP_LIMIT: "Agent 已达到本次查阅轮数上限，请缩小问题后重试。",
  AGENT_BUDGET_EXCEEDED: "Agent 查阅资料已达到本次上限，请缩小范围后重试。",
  AI_CANCELLED: "请求已取消或输入条件已变化。",
};
export const aiErrorMessage = (code: string) => messages[code] || code;

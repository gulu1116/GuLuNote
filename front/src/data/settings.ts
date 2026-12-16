import { type Preferences, uid } from "./types";
import { api, connect } from "./server";

export function targets(p: Preferences) {
  return {
    version_limit: p.historyLimit,
    trash_retention_days: p.retentionDays ?? 0,
    attachment_max_bytes: p.attachmentLimit * 1048576,
    timezone: p.timezone ?? "Asia/Shanghai",
    video_extensions: p.videoExtensions ?? [".mp4", ".webm"],
    ai_enabled: p.aiEnabled ?? false,
    automation_enabled: p.automationEnabled ?? false,
  };
}

export type PendingSettings = {
  values: Preferences;
  operation?: string;
  deviceOnly?: boolean;
  reason: string;
};

export function settingsKey(scope: string, form: string) {
  return "gulunote.settings." + scope + "." + form;
}

export function pendingSettings(key: string): PendingSettings | undefined {
  try {
    return JSON.parse(localStorage.getItem(key) || "null") ?? undefined;
  } catch {
    return undefined;
  }
}

export async function checkSettings(scope: string, operation: string) {
  const current = await connect();
  if (scope !== current.library_id + "." + current.library_epoch)
    throw Error("知识库已变化，请先取回原输入");
  const receipt = await api(
    "/operations/" + operation + "?library_epoch=" + current.library_epoch,
  );
  return receipt.state === "committed";
}

export async function saveSettings(
  input: Preferences,
  previous: Preferences,
  settings: Record<string, { revision: string }>,
  form: string,
) {
  const before = targets(previous);
  const changes = Object.entries(targets(input))
    .filter(
      ([k, v]) =>
        JSON.stringify(before[k as keyof typeof before]) !== JSON.stringify(v),
    )
    .map(([key, value]) => ({
      key,
      value,
      expected_revision: settings[key]?.revision ?? "0",
    }));
  if (!changes.length || form === "appearance") return;
  const scope = input.settingsScope || "";
  const key = settingsKey(scope, form);
  if (pendingSettings(key)?.operation) throw Error("请先核对原操作回执");
  const persist = (reason: string, operation?: string) => {
    try {
      localStorage.setItem(
        key,
        JSON.stringify({ values: input, reason, operation }),
      );
    } catch {
      throw Error("无法保存本机输入，请先复制设置再重试");
    }
  };
  const operation = uid();
  let submitted = false;
  try {
    const current = await connect();
    if (
      !current.capabilities?.settings_batch_v1 ||
      !current.capabilities.management
    )
      throw Error("请在支持整批设置的部署机修改库设置");
    if (
      scope !== current.library_id + "." + current.library_epoch ||
      input.settingsRevision !== current.capabilities.feature_state.revision
    )
      throw Error("设置已变化，请刷新并重新核对");
    const body = {
      library_id: current.library_id,
      library_epoch: current.library_epoch,
      authorization_version: current.authorization_version,
      operation_id: operation,
      expected_revision: input.settingsRevision,
      changes,
    };
    const post = (path: string, payload: unknown) =>
      api(
        "/settings/" + path,
        { method: "POST", body: JSON.stringify(payload) },
        false,
      );
    const impact = await post("preview", body);
    const history = Object.values(impact.history) as {
      remove: string[];
      protected: string[];
    }[];
    const summary = changes.map(
      ({ key, value }) => key + " · " + impact.previous[key] + " → " + value,
    );
    if (impact.confirmed.includes("permissions"))
      summary.push(
        "需重新复核 " +
          impact.pause_rules.length +
          " 条规则，停止 " +
          impact.jobs.length +
          " 个作业。已发请求无法撤回。",
      );
    summary.push("断连设备可能仍有输入。可取消并从同步与草稿导出。");
    if (!window.confirm(summary.join("\n"))) return false;
    if (
      impact.confirmed.includes("history") &&
      !window.confirm(
        "将永久清理 " +
          history.flatMap((v) => v.remove).length +
          " 个历史版本，保护 " +
          history.flatMap((v) => v.protected).length +
          " 个。确认调整上限？",
      )
    )
      return false;
    if (
      impact.confirmed.includes("expiry") &&
      !window.confirm("到期后将永久删除回收组，无法撤销。确认保留天数？")
    )
      return false;
    persist("待核对", operation);
    submitted = true;
    const result = await post("batch", {
      ...body,
      expires: impact.expires,
      edit_token: impact.edit_token,
      confirmed: impact.confirmed,
    });
    if (pendingSettings(key)?.operation === operation)
      localStorage.removeItem(key);
    return result;
  } catch (e) {
    const status = (e as { status?: number }).status;
    if (submitted && (!status || status >= 500))
      throw Error("设置待核对，请查询原操作回执，未自动重发");
    persist((e as Error).message);
    throw e;
  }
}

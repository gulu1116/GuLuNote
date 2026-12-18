import { defaultPreferences, type Preferences, uid } from "./types";
import { api, connect } from "./server";

export function targets(p: Preferences) {
  return {
    version_limit: p.historyLimit,
    trash_retention_days: p.retentionDays ?? 0,
    attachment_max_bytes: p.attachmentLimit * 1048576,
    timezone: p.timezone ?? "Asia/Shanghai",
    video_extensions: p.videoExtensions ?? [".mp4", ".webm"],
    capture_enabled: p.captureEnabled ?? false,
    period_enabled: p.periodEnabled ?? false,
    inline_todos_enabled: p.inlineTodosEnabled ?? false,
    projects_enabled: p.projectsEnabled ?? false,
    templates_enabled: p.templatesEnabled ?? false,
    clips_enabled: p.clipsEnabled ?? false,
    views_enabled: p.viewsEnabled ?? false,
    reports_enabled: p.reportsEnabled ?? false,
    reminders_enabled: p.remindersEnabled ?? false,
    focus_enabled: p.focusEnabled ?? false,
    habits_enabled: p.habitsEnabled ?? false,
    writing_enabled: p.writingEnabled ?? false,
    occasions_enabled: p.occasionsEnabled ?? false,
    handoff_enabled: p.handoffEnabled ?? false,
    word_history_enabled: p.wordHistoryEnabled ?? false,
    activity_history_enabled: p.activityHistoryEnabled ?? false,
    ai_enabled: p.aiEnabled ?? false,
    automation_enabled: p.automationEnabled ?? false,
  };
}

export type PendingSettings = {
  values: Preferences;
  operation?: string;
  attempt?: string;
  generation?: string;
  settled?: boolean;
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

export class SupersededSettings extends Error {}

export const settingsResultKey = (key: string, operation: string) =>
  key + ".result." + operation;

export function settingsHistory(key: string) {
  try {
    return Object.keys(localStorage)
      .filter((k) => k.startsWith(settingsResultKey(key, "")))
      .flatMap((k) => pendingSettings(k) ?? []);
  } catch {
    return [];
  }
}

function archive(key: string, previous: PendingSettings) {
  const id = previous.attempt || previous.operation;
  if (id && !pendingSettings(settingsResultKey(key, id))?.settled)
    localStorage.setItem(
      settingsResultKey(key, id),
      JSON.stringify({ ...previous, attempt: id }),
    );
}

// 查询回执或放弃只处理用户看到的那一份。查询期间它可能已移到历史中。
export function settleSettings(
  key: string,
  row: PendingSettings,
  reason: string,
) {
  const id = row.attempt || row.operation;
  const current = JSON.stringify(pendingSettings(key)) === JSON.stringify(row);
  const stored = id && pendingSettings(settingsResultKey(key, id));
  if (
    !current &&
    (!stored ||
      stored.operation !== row.operation ||
      stored.generation !== row.generation ||
      stored.settled)
  )
    return false;
  if (id)
    archive(key, {
      ...row,
      attempt: id,
      operation: undefined,
      settled: true,
      reason,
    });
  if (current) localStorage.removeItem(key);
  return current;
}

// 用户修正仍在核对的表单时先分离旧操作，刷新后仍可分别取回。
export function editSettings(key: string, values: Preferences) {
  const old = pendingSettings(key);
  if (!old || old.deviceOnly) return;
  archive(key, old);
  const draft = { values, generation: uid(), reason: "输入已修改，尚未保存" };
  localStorage.setItem(key, JSON.stringify(draft));
  return draft;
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

// 清理只读已生效的库值，不借用编辑表单，更不提交其中未保存的设置。
export async function reviewHistory(scope: string) {
  const key = settingsKey(scope, "history");
  const pending = pendingSettings(key);
  if (pending?.operation) {
    if (!(await checkSettings(scope, pending.operation)))
      throw Error("清理仍待核对，未重新提交");
    settleSettings(key, pending, "清理提交已确认");
    return "已查到清理回执，请查看任务进度";
  }
  const current = await connect();
  if (
    scope !== current.library_id + "." + current.library_epoch ||
    !current.capabilities?.management ||
    !current.capabilities.settings_batch_v1
  )
    throw Error("请在当前知识库的部署机重新预览");
  const settings = await api("/settings", { cache: "no-store" });
  const input = {
    ...defaultPreferences,
    settingsScope: scope,
    settingsRevision: current.capabilities.feature_state.revision,
    historyLimit: settings.version_limit.value,
  };
  if (pendingSettings(key)?.operation) throw Error("请先核对清理回执");
  const result = await saveSettings(input, input, settings, "history");
  if (!result) return "已取消，未提交清理";
  return result.job_ids.length
    ? "已提交清理，请查看任务进度"
    : "当前没有可清理的历史版本";
}

export async function saveSettings(
  input: Preferences,
  previous: Preferences,
  settings: Record<string, { revision: string }>,
  form: string,
) {
  const historyOnly = form === "history";
  const before = targets(previous);
  const changes = Object.entries(targets(input))
    .filter(([k, v]) =>
      historyOnly
        ? k === "version_limit"
        : JSON.stringify(before[k as keyof typeof before]) !==
          JSON.stringify(v),
    )
    .map(([key, value]) => ({
      key,
      value,
      expected_revision: settings[key]?.revision ?? "0",
    }));
  if (!changes.length || form === "appearance") return;
  const scope = input.settingsScope || "";
  const key = settingsKey(scope, form);
  const prior = pendingSettings(key);
  if (prior?.operation) {
    if (
      JSON.stringify(targets(prior.values)) === JSON.stringify(targets(input))
    )
      throw Error("请先核对原操作回执");
    archive(key, prior);
  }
  const operation = uid();
  const generation = uid();
  const original = {
    values: structuredClone(input),
    attempt: operation,
    generation,
  };
  let marker = "";
  // 完整快照同时绑定本表单的输入代次、操作号和待查状态。
  const owns = () => localStorage.getItem(key) === marker;
  const persist = (reason: string, sent = false) => {
    const next = JSON.stringify({
      ...original,
      reason,
      operation: sent ? operation : undefined,
    });
    try {
      localStorage.setItem(key, next);
      marker = next;
    } catch {
      throw Error("无法保存本机输入，请先复制设置再重试");
    }
  };
  const late = (reason: string, unknown = false): never => {
    archive(key, {
      ...original,
      reason,
      operation: unknown ? operation : undefined,
    });
    throw new SupersededSettings("已保留更新的输入，原操作结果请单独核对");
  };
  const checkPreview = () => {
    if (!owns()) late("原预览已失效，未提交");
  };
  const cancel = () => {
    checkPreview();
    if (prior && !prior.operation)
      localStorage.setItem(key, JSON.stringify(prior));
    else localStorage.removeItem(key);
    return false as const;
  };
  persist("预览尚未确认，未提交");
  let submitted = false;
  try {
    const current = await connect();
    checkPreview();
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
    checkPreview();
    const history = Object.values(impact.history) as {
      remove: string[];
      protected: string[];
    }[];
    if (historyOnly) {
      if (
        impact.history_only !== true ||
        impact.previous.version_limit !== input.historyLimit ||
        !impact.confirmed.includes("history")
      )
        throw Error("无法确认当前上限，请刷新后重新预览");
      if (!history.some((v) => v.remove.length)) {
        cancel();
        return { job_ids: [] };
      }
    }
    const summary = changes.map(
      ({ key, value }) => key + " · " + impact.previous[key] + " → " + value,
    );
    if (impact.confirmed.includes("workflows")) {
      const queued = await (await import("../captures/client")).pending();
      summary.push(
        "未同步速记 " +
          queued.length +
          " 条。开关变更后需重新确认待发内容，原日记和任务保留。",
      );
    }
    if (changes.some((x) => x.key === "timezone"))
      summary.push("精确时刻按新时区显示，日期和历史库日不变。本次不提醒。");
    if (impact.confirmed.includes("permissions"))
      summary.push(
        "需重新复核 " +
          impact.pause_rules.length +
          " 条规则，停止 " +
          impact.jobs.length +
          " 个作业。已发请求无法撤回。",
      );
    summary.push("断连设备可能仍有输入。可取消并从同步与草稿导出。");
    if (!historyOnly && !window.confirm(summary.join("\n"))) return cancel();
    if (
      impact.confirmed.includes("history") &&
      !window.confirm(
        "将永久清理 " +
          history.flatMap((v) => v.remove).length +
          " 个历史版本，保护 " +
          history.flatMap((v) => v.protected).length +
          (historyOnly
            ? " 个。保持已保存的上限 " +
              input.historyLimit +
              " 不变。断连设备可能仍有输入，可先从同步与草稿导出。确认清理？"
            : " 个。确认调整上限？"),
      )
    )
      return cancel();
    if (
      impact.confirmed.includes("expiry") &&
      !window.confirm("到期后将永久删除回收组，无法撤销。确认保留天数？")
    )
      return cancel();
    checkPreview();
    persist("待核对", true);
    submitted = true;
    const result = await post("batch", {
      ...body,
      expires: impact.expires,
      edit_token: impact.edit_token,
      confirmed: impact.confirmed,
    });
    if (!owns()) late("原批次已提交，请以刷新后的当前修订为准");
    localStorage.removeItem(key);
    return result;
  } catch (e) {
    const status = (e as { status?: number }).status;
    if (e instanceof SupersededSettings) throw e;
    const unknown = submitted && (!status || status >= 500 || status === 408);
    const reason = unknown
      ? "设置待核对，请查询原操作回执，未自动重发"
      : (e as Error).message;
    if (!owns()) late(reason, unknown);
    if (unknown) throw Error(reason);
    persist(reason);
    throw e;
  }
}

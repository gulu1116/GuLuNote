import { featureValues } from "../data/features";
import { Diagnostics } from "../components/Diagnostics";
import { AutoRules } from "../components/AutoRules";
import { ClassificationPreferences } from "../components/ClassificationPreferences";
import { FeatureSettings } from "../components/FeatureSettings";
import {
  settingsKey,
  pendingSettings,
  checkSettings,
  reviewHistory,
  settingsHistory,
  editSettings,
  CancelledSettings,
  SupersededSettings,
  settleSettings,
} from "../data/settings";
import { api, capabilities } from "../data/server";
import { ProviderSettings, RuntimeAccess } from "../components/ServerSettings";
import { resolveCreated } from "../data/repository";
import { useEffect, useRef, useState } from "react";
import {
  useBlocker,
  useNavigate,
  useParams,
  useSearchParams,
} from "react-router-dom";
import { useLibrary } from "../data/context";
import { type LibraryData, type Preferences } from "../data/types";
import { demoMode, restoreDemo } from "../data/repository";
import { PageHead, ErrorMessage, Modal } from "../components/Primitives";
import { DesktopTools } from "../components/DesktopTools";
import { aiErrorMessage } from "../lib/ai-errors";
import { aiPhase } from "../lib/providers";
import { ReadingSettings } from "../components/ReadingSettings";
import {
  ResizeHandle,
  usePanelWidth,
  useAvailableWidth,
} from "../components/ResizeHandle";
import { useUnsavedChanges } from "../hooks/unsaved";
import { backupBrowser, inspectBackup } from "../lib/backup";
const cards = [
  ["features", "功能管理", "启动页、工作管理与授权"],
  ["appearance", "阅读与显示", "明暗、字号与阅读宽度"],
  ["editor", "编辑与保存", "默认源码编辑、阅读字号与手动版本保留"],
  ["ai", "AI 服务", "服务商、模型、调用范围与连接状态"],
  ["storage", "文件与存储", "图片、普通附件及当前空间占用"],
  ["data", "备份与恢复", "完整备份、恢复与数据维护"],
  ["connection", "连接与访问", "本机服务、局域网地址及当前状态"],
];
export function Settings() {
  const navigate = useNavigate();
  const { tab } = useParams();
  const current = cards.some((c) => c[0] === tab) ? tab! : "features";
  const category = useRef<HTMLElement>(null);
  useEffect(() => {
    const nav = category.current;
    const active = nav?.querySelector<HTMLElement>('[aria-current="page"]');
    if (nav && active && nav.scrollWidth > nav.clientWidth)
      nav.scrollLeft +=
        active.getBoundingClientRect().left -
        nav.getBoundingClientRect().left -
        (nav.clientWidth - active.offsetWidth) / 2;
  }, [current]);
  const availableWidth = useAvailableWidth(".workspace");
  const [width, setWidth] = usePanelWidth(
    "settings",
    180,
    140,
    Math.max(140, Math.min(300, availableWidth - 400)),
  );
  return (
    <section className="content-panel">
      <PageHead kicker="" title="设置与数据" />
      <div
        className="settings-layout"
        style={{ gridTemplateColumns: `${width}px 6px minmax(0,1fr)` }}
      >
        <nav ref={category} className="settings-nav" aria-label="设置分类">
          {cards.map(([id, title]) => (
            <button
              key={id}
              className={`nav ${current === id ? "active" : ""}`}
              aria-current={current === id ? "page" : undefined}
              onClick={() => navigate("/settings/" + id)}
            >
              {title}
            </button>
          ))}
        </nav>
        <ResizeHandle
          label="调整设置导航宽度"
          value={width}
          onChange={setWidth}
          min={140}
          max={300}
          reset={180}
        />
        {current === "appearance" ? (
          <ReadingSettings />
        ) : (
          <SettingsPanel key={current} tab={current} onClose={() => {}} />
        )}
      </div>
    </section>
  );
}
function SettingsPanel({ tab, onClose }: { tab: string; onClose: () => void }) {
  const {
    data,
    run,
    replace,
    notify,
    reload,
    error: connectionError,
  } = useLibrary();
  const [prefs, assignPrefs] = useState<Preferences>(data!.preferences),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [restore, setRestore] = useState<LibraryData | null>(null);
  const [params, setParams] = useSearchParams();
  const rules = params.get("tab") === "rules";
  const scope = data!.preferences.settingsScope || "";
  const key = settingsKey(scope, tab);
  const featureSave = useRef<HTMLButtonElement>(null);
  const receipt = useRef<HTMLButtonElement>(null);
  const returnKey = useRef<string | null>(null);
  useEffect(() => {
    if (busy || !returnKey.current) return;
    const origin = returnKey.current;
    returnKey.current = null;
    if (key !== origin || document.activeElement !== document.body) return;
    const target = receipt.current ?? featureSave.current;
    // 回执消失后，避免底部的结果提示遮住刚恢复焦点的保存按钮。
    target?.scrollIntoView({ block: "center", inline: "nearest" });
    target?.focus();
  }, [busy, key]);
  const [pending, setPending] = useState(() => pendingSettings(key));
  const [history, setHistory] = useState(() => settingsHistory(key));
  useEffect(() => {
    const refresh = () => {
      setPending(pendingSettings(key));
      setHistory(settingsHistory(key));
    };
    refresh();
    window.addEventListener("storage", refresh);
    return () => window.removeEventListener("storage", refresh);
  }, [key]);
  const [usage, setUsage] = useState<{
    attachment_bytes: number;
    other_file_bytes: number;
    database_estimated_bytes: number;
    total_estimated_bytes: number;
  } | null>(null);
  const [usageError, setUsageError] = useState("");
  const changed =
    JSON.stringify(prefs) !== JSON.stringify(data!.preferences) || !!restore;
  useUnsavedChanges(changed, tab !== "features");
  const blocker = useBlocker(
    ({ currentLocation, nextLocation }) =>
      tab === "features" &&
      (busy || changed) &&
      currentLocation.pathname !== nextLocation.pathname,
  );
  useEffect(() => {
    if (blocker.state !== "blocked") return;
    if (!busy && confirm("离开并放弃尚未保存的功能设置？")) blocker.proceed();
    else blocker.reset();
  }, [blocker, busy]);
  const [preview, setPreview] = useState<string[]>([]);
  const resolve = useRef<((accepted: boolean) => void) | undefined>(undefined);
  useEffect(() => () => resolve.current?.(false), []);
  const review = (lines: string[]) =>
    new Promise<boolean>((done) => {
      resolve.current = done;
      setPreview(lines);
    });
  const finishReview = (accepted: boolean) => {
    resolve.current?.(accepted);
    resolve.current = undefined;
    setPreview([]);
  };
  const [videoInput, setVideoInput] = useState(
    (prefs.videoExtensions || [".mp4", ".webm"]).join(", "),
  );
  useEffect(() => {
    let active = true;
    if (tab === "storage" && !demoMode) {
      api("/storage/usage")
        .then((value) => {
          if (active) setUsage(value);
        })
        .catch((e) => {
          if (active) setUsageError((e as Error).message);
        });
    }
    return () => {
      active = false;
    };
  }, [tab]);

  const readOnly =
    !demoMode &&
    !(capabilities()?.management && capabilities()?.settings_batch_v1);
  const restoreValues = (values: Preferences) => {
    assignPrefs(values);
    setVideoInput((values.videoExtensions || []).join(", "));
  };
  const [dirty, setDirty] = useState(false);
  const setPrefs = (v: Preferences) => {
    setDirty(true);
    assignPrefs(v);
    try {
      const draft = editSettings(key, v);
      if (draft) {
        setPending(draft);
        setHistory(settingsHistory(key));
      }
    } catch {
      setError("本机暂存失败，离开前请先复制输入");
    }
  };
  useEffect(() => {
    if (!busy && !dirty) restoreValues(data!.preferences);
  }, [data!.preferences, busy]);

  const save = () =>
    void action(async () => {
      try {
        await run({
          type: "preferences",
          preferences: prefs,
          form: tab,
          review: tab === "features" ? review : undefined,
        });
        if (pending?.deviceOnly) settleSettings(key, pending, "本机设置已保存");
        setDirty(false);
        notify("设置已保存");
        onClose();
      } catch (e) {
        if (e instanceof CancelledSettings) return;
        if (e instanceof SupersededSettings) {
          notify(e.message);
          return;
        }
        if (pendingSettings(key)) {
          setDirty(false);
          restoreValues(data!.preferences);
          await reload();
        }
        throw e;
      } finally {
        setPending(pendingSettings(key));
        setHistory(settingsHistory(key));
      }
    });
  const title = cards.find((c) => c[0] === tab)?.[1] || "设置";
  const action = async (fn: () => Promise<unknown>) => {
    if (
      tab === "features" &&
      (document.activeElement === featureSave.current ||
        document.activeElement === receipt.current)
    )
      returnKey.current = key;
    setBusy(true);
    setError("");
    try {
      await fn();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const enableAI = (feature: "ai" | "automation") =>
    void action(async () => {
      try {
        await run({
          type: "preferences",
          form: tab,
          review,
          preferences: {
            ...data!.preferences,
            [feature === "ai" ? "aiEnabled" : "automationEnabled"]: true,
          },
        });
        window.dispatchEvent(new Event("gulunote:providers"));
      } catch (e) {
        if (!(e instanceof CancelledSettings)) throw e;
      } finally {
        setPending(pendingSettings(key));
      }
    });
  return (
    <div className="settings-content">
      <h2>{title}</h2>
      {!!preview.length && (
        <Modal
          title="确认功能变更"
          onClose={() => finishReview(false)}
          footer={
            <>
              <button className="secondary" onClick={() => finishReview(false)}>
                继续编辑
              </button>
              <button className="primary" onClick={() => finishReview(true)}>
                确认保存
              </button>
            </>
          }
        >
          {preview.map((line, i) => (
            <p
              key={i}
              className={line.includes("→") ? "feature-change" : "inline-note"}
            >
              {line}
            </p>
          ))}
        </Modal>
      )}
      <ErrorMessage message={error} />
      {history.map((row) => (
        <details key={row.attempt}>
          <summary>此前的操作 · {row.reason}</summary>
          <p>操作号 {row.attempt}</p>
          <pre style={{ whiteSpace: "pre-wrap" }}>
            {JSON.stringify(row.values, null, 2)}
          </pre>
          {row.operation && (
            <button
              className="secondary"
              disabled={busy}
              onClick={() =>
                void action(async () => {
                  const operation = row.operation!;
                  const committed = await checkSettings(scope, operation);
                  if (!committed) {
                    setError("暂未查到原回执，没有重发。");
                    return;
                  }
                  settleSettings(key, row, "已查到提交回执");
                  setHistory(settingsHistory(key));
                })
              }
            >
              查询此前的回执
            </button>
          )}
        </details>
      ))}
      {pending && (
        <section role="alert">
          <strong>
            {pending.operation ? "待核对" : "未保存"} · {pending.reason}
          </strong>
          <details>
            <summary>查看未确认输入</summary>
            <pre style={{ whiteSpace: "pre-wrap" }}>
              {JSON.stringify(pending.values, null, 2)}
            </pre>
          </details>
          {pending.operation ? (
            <button
              ref={receipt}
              className="secondary"
              disabled={busy}
              onClick={() =>
                void action(async () => {
                  const committed = await checkSettings(
                    scope,
                    pending.operation!,
                  );
                  await reload();
                  if (committed) {
                    settleSettings(key, pending, "已查到提交回执");
                    setPending(pendingSettings(key));
                    setHistory(settingsHistory(key));
                    notify("已查到提交回执，已刷新设置");
                  } else setError("暂未查到回执，没有重发。请稍后再核对。");
                })
              }
            >
              查询原回执
            </button>
          ) : (
            <button
              className="secondary"
              onClick={() => {
                const p = pending.values;
                const device = {
                  fontSize: p.fontSize,
                  readingWidth: p.readingWidth,
                  footnotes: p.footnotes,
                  toc: p.toc,
                  html: p.html,
                };
                const fields = pending.deviceOnly
                  ? device
                  : tab === "features"
                    ? featureValues(p)
                    : tab === "storage"
                      ? {
                          attachmentLimit: p.attachmentLimit,
                          videoExtensions: p.videoExtensions,
                        }
                      : {
                          ...device,
                          historyLimit: p.historyLimit,
                          retentionDays: p.retentionDays,
                          timezone: p.timezone,
                        };
                restoreValues({ ...data!.preferences, ...fields });
                setDirty(true);
              }}
            >
              取回输入并修正
            </button>
          )}
          <button
            className="secondary"
            onClick={() => {
              if (confirm("放弃这份未确认输入？")) {
                if (!settleSettings(key, pending, "已放弃原输入")) {
                  setPending(pendingSettings(key));
                  return;
                }
                setHistory(settingsHistory(key));
                setPending(undefined);
                restoreValues(data!.preferences);
                setDirty(false);
                featureSave.current?.focus();
              }
            }}
          >
            放弃
          </button>
        </section>
      )}
      {tab === "features" && (
        <FeatureSettings
          prefs={prefs}
          update={setPrefs}
          reset={() => {
            restoreValues(data!.preferences);
            setDirty(false);
            setError("");
          }}
          save={save}
          saveRef={featureSave}
          busy={busy}
        />
      )}
      {tab === "editor" && (
        <>
          <p>默认模式：Markdown 源码</p>
          <p>停止输入 3 秒保存当前内容。主动手动保存才创建历史版本。</p>
          <div className="settings-fields">
            <fieldset>
              <legend>时间与预览</legend>
              <label>
                知识库时区
                <input
                  className="form-input"
                  disabled={readOnly || busy}
                  value={prefs.timezone ?? "Asia/Shanghai"}
                  onChange={(e) =>
                    setPrefs({ ...prefs, timezone: e.target.value })
                  }
                  placeholder="Asia/Shanghai"
                />
              </label>
              <p className="inline-note">
                用于“今天”等计划日期，例如 Asia/Shanghai、America/Los_Angeles 或
                UTC。
              </p>
              {(
                [
                  ["footnotes", "显示脚注"],
                  ["toc", "预览顶部显示自动目录"],
                  ["html", "显示安全的 HTML 排版"],
                ] as const
              ).map(([key, label]) => (
                <label key={key}>
                  <input
                    type="checkbox"
                    checked={!!prefs[key]}
                    onChange={(e) =>
                      setPrefs({ ...prefs, [key]: e.target.checked })
                    }
                  />
                  {label}
                </label>
              ))}
              <p className="inline-note">
                这些开关只影响显示，原文始终保留。HTML
                会过滤脚本、事件和嵌入页面。
              </p>
            </fieldset>
            <fieldset>
              <legend>阅读与历史</legend>
              {!demoMode && (
                <label>
                  回收站保留天数
                  <select
                    className="form-input"
                    disabled={readOnly || busy}
                    value={prefs.retentionDays ?? 0}
                    onChange={(e) =>
                      setPrefs({
                        ...prefs,
                        retentionDays: Number(e.target.value),
                      })
                    }
                  >
                    {[0, 30, 90, 365].map((d) => (
                      <option key={d} value={d}>
                        {d || "永不自动清理"}
                      </option>
                    ))}
                  </select>
                </label>
              )}
              <label>
                阅读字号：{prefs.fontSize}px
                <input
                  className="form-input"
                  type="range"
                  min="15"
                  max="24"
                  value={prefs.fontSize}
                  onChange={(e) =>
                    setPrefs({ ...prefs, fontSize: +e.target.value })
                  }
                />
              </label>
              <label>
                阅读宽度
                <select
                  className="form-input"
                  value={prefs.readingWidth}
                  onChange={(e) =>
                    setPrefs({ ...prefs, readingWidth: +e.target.value })
                  }
                >
                  {[680, 760, 820].map((n) => (
                    <option key={n}>{n}</option>
                  ))}
                </select>
              </label>
              <label>
                保留手动版本数量
                <input
                  className="form-input"
                  type="number"
                  min="1"
                  max="200"
                  disabled={readOnly || busy}
                  value={prefs.historyLimit}
                  onChange={(e) =>
                    setPrefs({
                      ...prefs,
                      historyLimit: Math.max(1, Math.min(200, +e.target.value)),
                    })
                  }
                />
              </label>
            </fieldset>
          </div>
          <button className="primary" disabled={busy} onClick={save}>
            保存设置
          </button>
        </>
      )}
      {tab === "storage" && (
        <>
          <label>
            普通附件上限（MiB）
            <input
              className="form-input"
              type="number"
              min="1"
              max="1024"
              disabled={readOnly || busy}
              value={prefs.attachmentLimit}
              onChange={(e) =>
                setPrefs({
                  ...prefs,
                  attachmentLimit: Math.max(1, Math.min(1024, +e.target.value)),
                })
              }
            />
          </label>
          <p>正文图片不套用普通附件上限；无法解码的格式保留原文件。</p>
          <label>
            允许的视频扩展名（用逗号分隔，留空表示不限）
            <input
              className="form-input"
              disabled={readOnly || busy}
              value={videoInput}
              onChange={(e) => {
                setVideoInput(e.target.value);
                setPrefs({
                  ...prefs,
                  videoExtensions: e.target.value
                    .split(/[,，\s]+/)
                    .filter(Boolean),
                });
              }}
            />
          </label>
          <div className="file-row">
            已保存附件
            <small>
              {data!.assets.length} 个 ·{" "}
              {(
                data!.assets.reduce((s, a) => s + a.size, 0) /
                1024 /
                1024
              ).toFixed(2)}{" "}
              MiB（文件字节合计）
            </small>
          </div>
          {demoMode ? (
            <p className="inline-note">
              此统计仅覆盖当前浏览器演示数据，不代表服务端磁盘占用。
            </p>
          ) : usageError ? (
            <ErrorMessage message={`存储统计失败：${usageError}`} />
          ) : !usage ? (
            <p role="status">正在计算存储占用…</p>
          ) : (
            <div aria-label="服务端存储占用">
              <p>
                当前原文件：{(usage.attachment_bytes / 1048576).toFixed(2)} MiB
              </p>
              <p>
                其他应用文件：{(usage.other_file_bytes / 1048576).toFixed(2)}{" "}
                MiB
              </p>
              <p>
                数据库估算：
                {(usage.database_estimated_bytes / 1048576).toFixed(2)} MiB
              </p>
              <p>
                合计约：{(usage.total_estimated_bytes / 1048576).toFixed(2)} MiB
              </p>
              <p className="inline-note">
                其他文件包含缩略图、临时文件、日志及放在数据目录内的备份。数据库按
                MySQL 分配空间估算，不含 MySQL
                共享日志；统计可能随后台任务变化。
              </p>
            </div>
          )}
          <button className="primary" disabled={busy} onClick={save}>
            保存设置
          </button>
        </>
      )}
      {tab === "connection" && (
        <>
          <p>当前模式：{demoMode ? "浏览器独立演示" : "同源本地服务"}</p>
          <p>
            本机服务：
            {demoMode ? "未接入" : connectionError ? "不可达" : "已连接"}
          </p>
          <p>当前设备连接地址：{location.origin}</p>
          {!demoMode && <RuntimeAccess />}
          <button className="secondary" onClick={() => void reload()}>
            重新检查
          </button>
        </>
      )}
      {tab === "ai" &&
        (demoMode ? (
          <p>Mock 模式 · 未调用真实模型</p>
        ) : (
          <>
            <nav className="ai-settings-tabs" aria-label="AI 设置">
              {["服务连接", "自动整理"].map((label, index) => (
                <button
                  className="service-tab"
                  key={label}
                  aria-current={rules === !!index ? "page" : undefined}
                  onClick={() => {
                    const next = new URLSearchParams(params);
                    next.delete("add");
                    if (index) next.set("tab", "rules");
                    else next.delete("tab");
                    setParams(next);
                  }}
                >
                  {label}
                </button>
              ))}
            </nav>
            {rules ? (
              <>
                <AutoRules onEnable={enableAI} saving={busy} />
                <ClassificationPreferences />
              </>
            ) : (
              <ProviderSettings
                enabled={!!data!.preferences.aiEnabled}
                saving={busy}
                onEnable={() => enableAI("ai")}
              />
            )}
          </>
        ))}
      {tab === "data" && (
        <>
          {!demoMode && <DesktopTools />}
          {demoMode && (
            <div className="file-row">
              <h3>浏览器演示数据备份</h3>
              <p className="inline-note">
                {demoMode
                  ? "包含此浏览器的笔记、目录、任务、附件与手动版本。此包不是 MySQL 服务端备份。"
                  : "当前请按运行说明停止服务后备份；网页备份入口尚未开放。"}
              </p>
              <button
                className="secondary"
                disabled={busy || !demoMode}
                onClick={() =>
                  void action(async () => {
                    await backupBrowser(data!);
                  })
                }
              >
                {demoMode ? "创建备份" : "请使用运行说明中的备份流程"}
              </button>
            </div>
          )}
          {demoMode && (
            <div className="file-row">
              <h3>恢复浏览器备份</h3>
              <label className="secondary file-button">
                选择备份并预检
                <input
                  type="file"
                  accept=".zip"
                  disabled={!demoMode || busy}
                  onChange={(e) => {
                    const f = e.target.files?.[0];
                    if (f)
                      void action(async () =>
                        setRestore(await inspectBackup(f)),
                      );
                  }}
                />
              </label>
              {restore && (
                <div className="danger-zone">
                  <p>
                    预检通过：{restore.notes.length} 篇笔记、
                    {restore.tasks.length} 个事项、{restore.assets.length}{" "}
                    个附件。恢复将覆盖当前浏览器演示库。
                  </p>
                  <button
                    className="secondary"
                    onClick={() => setRestore(null)}
                  >
                    取消
                  </button>{" "}
                  <button
                    className="danger-button"
                    disabled={busy}
                    onClick={() =>
                      void action(async () => {
                        replace(await restoreDemo(restore));
                        setRestore(null);
                        notify("浏览器数据已恢复");
                        onClose();
                      })
                    }
                  >
                    确认覆盖恢复
                  </button>
                </div>
              )}
            </div>
          )}
          {busy && <p role="status">正在处理，请稍候…</p>}
        </>
      )}
    </div>
  );
}
export function Activity() {
  const { mode, data } = useLibrary();
  const scope = data?.preferences.settingsScope || "";
  const [reviewing, setReviewing] = useState(false);
  const [notice, setNotice] = useState("");
  const historyPending = pendingSettings(
    settingsKey(scope, "history"),
  )?.operation;
  const paused = (job: any) =>
    job.type === "history_prune" &&
    job.state === "failed" &&
    job.last_error === "PREVIEW_CHANGED";
  const review = async () => {
    setReviewing(true);
    setNotice("");
    try {
      setNotice(await reviewHistory(scope));
      await load();
    } catch (e) {
      setNotice((e as Error).message);
    } finally {
      setReviewing(false);
    }
  };
  const [jobs, setJobs] = useState<any[]>([]),
    [error, setError] = useState(""),
    [loading, setLoading] = useState(true);
  const load = async () => {
    try {
      const r = await api("/jobs?limit=100");
      setJobs(r.items);
      setError("");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  };
  useEffect(() => {
    if (mode === "demo") {
      setLoading(false);
      return;
    }
    let active = true;
    const update = async () => {
      if (active) await load();
    };
    void update();
    const timer = setInterval(update, 2000);
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, [mode]);
  const states: Record<string, string> = {
    pending: "等待处理",
    running: "正在处理",
    retry_wait: "稍后重试",
    succeeded: "已完成",
    failed: "处理失败",
    cancelled: "已停止",
    needs_confirmation: "需要你确认后重试",
  };
  const names: Record<string, string> = {
    history_prune: "版本清理",
    provider_test: "AI 服务测试",
    ai_question: "知识库问答",
    ai_analysis: "笔记分析",
    pdf_extract: "读取 PDF 文字",
    ai_auto_prepare: "自动整理准备",
    ai_auto_apply: "自动应用规则",
    delete: "永久清理资料",
    export: "导出笔记",
    import: "导入笔记",
    asset_process: "处理附件",
    asset_delete: "清理附件",
    codex_auth_cleanup: "清理官方账号授权",
  };
  return (
    <section className="content-panel">
      <PageHead
        kicker=""
        title="后台任务"
        description="自动更新任务进度。停止不会删除已保存的笔记。"
      />
      <button className="secondary" onClick={() => void load()}>
        刷新任务
      </button>{" "}
      {capabilities()?.management && <Diagnostics />}
      <ErrorMessage message={error} retry={() => void load()} />
      {mode !== "demo" &&
        capabilities()?.management &&
        capabilities()?.settings_batch_v1 &&
        (jobs.some(paused) || historyPending) && (
          <div>
            <p>库设置已保存。版本、依赖或上限发生变化时，相关清理会暂停。</p>
            <button
              className="secondary"
              disabled={reviewing}
              onClick={() => void review()}
            >
              {historyPending ? "核对清理回执" : "按当前上限重新预览清理"}
            </button>
          </div>
        )}
      {notice && <p role="status">{notice}</p>}
      {loading && <p role="status">正在读取任务…</p>}
      {!loading && !jobs.length && <p>暂无后台任务。</p>}
      {jobs.map((j) => (
        <article className="file-row" key={j.id}>
          <h3>{j.summary || names[j.type] || "后台处理"}</h3>
          <p>
            {states[j.state] || "状态暂不可用"}
            {j.state === "running" ? ` · ${aiPhase(j.phase)}` : ""} ·{" "}
            {new Date(j.created_at).toLocaleString("zh-CN")}
          </p>
          {j.result_json?.skipped && (
            <p className="inline-note">
              已跳过：{aiErrorMessage(j.result_json.skipped)}
            </p>
          )}
          {paused(j) ? (
            <p>
              库设置已保存，此批清理因版本、依赖或上限变化暂停。请在部署机重新预览。
            </p>
          ) : (
            j.last_error && (
              <ErrorMessage message={aiErrorMessage(j.last_error)} />
            )
          )}
          <div className="action-row">
            {j.result_url && (
              <a className="secondary" href={j.result_url}>
                查看分析结果
              </a>
            )}
            {["pending", "running", "retry_wait"].includes(j.state) && (
              <button
                className="secondary"
                onClick={() =>
                  void import("../data/server")
                    .then((s) => s.write(`/jobs/${j.id}/cancel`))
                    .then(load)
                    .catch((e) => setError(e.message))
                }
              >
                停止任务
              </button>
            )}
            {j.state === "succeeded" && j.result_json?.transfer_id && (
              <a
                className="secondary"
                href={`/api/v1/transfers/${j.result_json.transfer_id}/download`}
                download
              >
                下载导出文件
              </a>
            )}
            {!paused(j) &&
              ["failed", "cancelled", "needs_confirmation"].includes(
                j.state,
              ) && (
                <p>
                  已保存的数据仍保留。
                  {j.type === "provider_test" ? (
                    <a href="/settings/ai">检查 AI 配置并重新测试</a>
                  ) : j.type === "ai_question" ? (
                    <a href="/assistant">回到问答记录重试</a>
                  ) : (
                    <a href="/library">回到笔记并重新发起操作</a>
                  )}
                </p>
              )}
          </div>
        </article>
      ))}
    </section>
  );
}

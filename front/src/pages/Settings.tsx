import { AutoRules } from "../components/AutoRules";
import { ClassificationPreferences } from "../components/ClassificationPreferences";
import { api, exportServer } from "../data/server";
import {
  ProviderSettings,
  RuntimeAccess,
  ArchiveImport,
} from "../components/ServerSettings";
import { resolveCreated } from "../data/repository";
import { useEffect, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { useLibrary } from "../data/context";
import { type LibraryData, type Preferences, uid } from "../data/types";
import { demoMode, restoreDemo } from "../data/repository";
import { PageHead, ErrorMessage } from "../components/Primitives";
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
import { exportNote } from "../lib/export";
const cards = [
  ["appearance", "阅读与显示", "明暗、字号与阅读宽度"],
  ["editor", "编辑与保存", "默认源码编辑、阅读字号与手动版本保留"],
  ["ai", "AI 服务", "服务商、模型、调用范围与连接状态"],
  ["storage", "文件与存储", "图片、普通附件及当前空间占用"],
  ["data", "导入、导出与备份", "Markdown、目录压缩包、完整备份与恢复"],
  ["connection", "连接与访问", "本机服务、局域网地址及当前状态"],
];
export function Settings() {
  const navigate = useNavigate();
  const { tab } = useParams();
  const current = cards.some((c) => c[0] === tab) ? tab! : "editor";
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
        <nav className="settings-nav" aria-label="设置分类">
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
  const [prefs, setPrefs] = useState<Preferences>(data!.preferences),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [restore, setRestore] = useState<LibraryData | null>(null),
    [imports, setImports] = useState<{ name: string; body: string }[]>([]);
  const [usage, setUsage] = useState<{
    attachment_bytes: number;
    other_file_bytes: number;
    database_estimated_bytes: number;
    total_estimated_bytes: number;
  } | null>(null);
  const [usageError, setUsageError] = useState("");
  useUnsavedChanges(
    JSON.stringify(prefs) !== JSON.stringify(data!.preferences) ||
      imports.length > 0 ||
      !!restore,
  );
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

  const title = cards.find((c) => c[0] === tab)?.[1] || "设置";
  const action = async (fn: () => Promise<unknown>) => {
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
  return (
    <div className="settings-content">
      <h2>{title}</h2>
      <ErrorMessage message={error} />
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
                  value={prefs.timezone || "Asia/Shanghai"}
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
          <button
            className="primary"
            disabled={busy}
            onClick={() =>
              void action(async () => {
                await run({ type: "preferences", preferences: prefs });
                notify("编辑设置已保存");
                onClose();
              })
            }
          >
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
          <button
            className="primary"
            disabled={busy}
            onClick={() =>
              void action(async () => {
                await run({ type: "preferences", preferences: prefs });
                notify("附件设置已保存");
                onClose();
              })
            }
          >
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
          <p>当前页面地址：{location.origin}</p>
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
            <ProviderSettings />
            <ClassificationPreferences />
            <AutoRules />
          </>
        ))}
      {tab === "data" && (
        <>
          {!demoMode && <ArchiveImport />}
          <div className="file-row">
            <h3>导入 Markdown</h3>
            <p className="inline-note">
              先检查文件。全局导入进入待整理，同名内容以新笔记保留。
            </p>
            <label className="secondary file-button">
              选择 Markdown
              <input
                type="file"
                accept=".md,.markdown,text/markdown,text/plain"
                multiple
                onChange={(e) => {
                  const files = Array.from(e.target.files || []);
                  void action(async () =>
                    setImports(
                      await Promise.all(
                        files.map(async (f) => ({
                          name: f.name.replace(/\.(md|markdown)$/i, ""),
                          body: await f.text(),
                        })),
                      ),
                    ),
                  );
                }}
              />
            </label>
            {imports.map((f, i) => (
              <p key={i}>
                {f.name} · {f.body.length} 字符
              </p>
            ))}
            {imports.length > 0 && (
              <button
                className="primary"
                disabled={busy}
                onClick={() =>
                  void action(async () => {
                    for (const f of imports) {
                      let title = f.name;
                      if (data!.notes.some((n) => n.title === title))
                        title += "（导入）";
                      await run({
                        type: "note.create",
                        note: {
                          id: uid(),
                          title,
                          body: f.body,
                          folderId: null,
                          section: "inbox",
                          tags: [],
                          pinned: false,
                          favorite: false,
                          revision: 1,
                          createdAt: new Date().toISOString(),
                          updatedAt: new Date().toISOString(),
                        },
                      });
                    }
                    setImports([]);
                    notify("Markdown 已导入待整理");
                  })
                }
              >
                确认导入 {imports.length} 篇
              </button>
            )}
          </div>
          <div className="file-row">
            <h3>导出笔记</h3>
            <select
              className="form-input"
              aria-label="选择导出笔记"
              defaultValue=""
              onChange={(e) => {
                const n = data!.notes.find((n) => n.id === e.target.value);
                if (n)
                  void action(() =>
                    demoMode ? exportNote(n, data!) : exportServer(n.id),
                  );
                e.target.value = "";
              }}
            >
              <option value="">选择一篇笔记导出 Markdown / 附件包</option>
              {data!.notes.map((n) => (
                <option key={n.id} value={n.id}>
                  {n.title}
                </option>
              ))}
            </select>
            <p className="inline-note">
              PDF 在笔记的“导出 PDF”中通过浏览器打印保存，不包含应用装饰。
            </p>
          </div>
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
  const { mode } = useLibrary();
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
      </button>
      <ErrorMessage message={error} retry={() => void load()} />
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
          {j.last_error && (
            <ErrorMessage message={aiErrorMessage(j.last_error)} />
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
            {["failed", "cancelled", "needs_confirmation"].includes(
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

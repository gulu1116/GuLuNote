import { ask } from "../lib/confirm";
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import "../styles/automation.css";
import { api, write, connect, recoveryScope } from "../data/session";
import { useLibrary } from "../data/context";
import { folderPath } from "../lib/domain";
import { type Provider } from "../lib/providers";
import { ErrorMessage, Modal } from "./Primitives";

type Rule = {
  id: string;
  revision: string;
  name: string;
  source_folder_id: string;
  provider_id: string;
  mode: "suggest" | "organize";
  target_folder_id: string | null;
  keywords_json: string[];
  tag_names_json: string[];
  enabled: boolean;
  approved: boolean;
  daily_limit: number;
};
type Root = { code: string; root_folder_id: string };
const empty = {
  name: "",
  source_folder_id: "",
  provider_id: "",
  mode: "suggest" as Rule["mode"],
  target_folder_id: "",
  keywords: "",
  tag_names: "",
  enabled: false,
  daily_limit: 20,
  id: "",
  expected_revision: "0",
};

const endpoint = "/ai/organization/rules";
type Listing = {
  items: Rule[];
  can_manage: boolean;
  ai: boolean;
  automation: boolean;
  verified: string[];
};
type Preview = {
  items: { id: string; title: string; revision: string }[];
  remaining: number;
  revision: string;
  edit_token: string;
};
const words = (value: string) => [
  ...new Set(
    value
      .split(/[，,\n]/)
      .map((w) => w.trim())
      .filter(Boolean),
  ),
];

export function AutoRules({
  onEnable,
  saving,
}: {
  onEnable?: (scope: "ai" | "automation") => void;
  saving?: boolean;
}) {
  const { data } = useLibrary();
  const [rules, setRules] = useState<Listing>(),
    [providers, setProviders] = useState<Provider[]>([]),
    [roots, setRoots] = useState<Root[]>([]);
  const [form, setForm] = useState(empty),
    [open, setOpen] = useState(false),
    [preview, setPreview] = useState<{ rule: Rule; view: Preview }>();
  const [error, setError] = useState(""),
    [message, setMessage] = useState(""),
    [busy, setBusy] = useState(false);
  const generation = useRef(0);
  const load = async () => {
    const run = ++generation.current;
    const [r, p, s] = await Promise.all([
      api<Listing>(endpoint),
      api<{ items: Provider[] }>("/providers"),
      api<{ items: Root[] }>("/sections"),
      connect(),
    ]);
    if (run !== generation.current) return;
    setRules(r);
    setProviders(p.items);
    setRoots(s.items);
  };
  const refresh = () => void load().catch((e) => setError(e.message));
  useEffect(() => {
    refresh();
    window.addEventListener("gulunote:providers", refresh);
    window.addEventListener("focus", refresh);
    return () => {
      generation.current++;
      window.removeEventListener("gulunote:providers", refresh);
      window.removeEventListener("focus", refresh);
    };
  }, []);
  const canManage = rules?.can_manage;
  const verified = (id: string) => !!rules?.verified.includes(id);
  const ready = (id: string) => rules?.automation && verified(id);
  const folders = [
    ...roots.map((r) => ({
      id: r.root_folder_id,
      label: (
        {
          work: "工作",
          study: "学习",
          life: "生活",
          inbox: "待整理",
        } as Record<string, string>
      )[r.code],
    })),
    ...data!.folders.map((f) => ({
      id: f.id,
      label: folderPath(data!.folders, f.id, f.section),
    })),
  ];
  const act = async (action?: () => Promise<void>) => {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      await action?.();
      await load();
    } catch (e) {
      setError((e as Error).message);
      if (action) refresh();
    } finally {
      setBusy(false);
    }
  };
  const fields = (r: Rule) => ({
    id: r.id,
    expected_revision: r.revision,
    name: r.name,
    source_folder_id: r.source_folder_id,
    provider_id: r.provider_id,
    mode: r.mode,
    target_folder_id: r.target_folder_id,
    keywords: r.keywords_json,
    tag_names: r.tag_names_json,
    enabled: r.enabled,
    daily_limit: r.daily_limit,
  });
  const folder = (id: string) =>
    folders.find((f) => f.id === id)?.label || "原目录不可用";
  const provider = (id: string) => {
    const p = providers.find((item) => item.id === id);
    return p
      ? [p.display_name, p.kind === "mock" ? "模拟服务" : p.model]
          .filter(Boolean)
          .join(" · ")
      : "服务已移除";
  };
  const describe = (row: ReturnType<typeof fields>) => [
    folder(row.source_folder_id) +
      "及子目录 · " +
      (row.keywords.length
        ? "同时包含 " + row.keywords.join("、")
        : "全部笔记"),
    row.mode === "suggest"
      ? "只生成建议"
      : "移动到 " +
        folder(row.target_folder_id!) +
        (row.tag_names.length ? "，追加标签 " + row.tag_names.join("、") : ""),
    provider(row.provider_id) + " · 每日上限 " + row.daily_limit + " 篇",
  ];
  const save = async (row: ReturnType<typeof fields>) => {
    if (
      row.enabled &&
      !(await ask({
        title: "启用自动整理",
        message:
          "启用「" +
          row.name +
          "」后，之后保存的匹配笔记将自动发送给所选服务分析。已有笔记需要另行确认。",
        detail: describe(row),
        confirm: "确认启用",
        cancel: "暂不启用",
        danger: true,
      }))
    )
      return;
    void act(async () => {
      await write(endpoint, { ...row, id: row.id || null });
      setOpen(false);
      setMessage(
        row.enabled
          ? "规则已启用，之后保存的匹配笔记将自动处理。"
          : "规则已保存，当前已暂停。",
      );
    });
  };
  const review = (rule: Rule) =>
    void act(async () => {
      const before = recoveryScope();
      const boot = await connect();
      if (before !== recoveryScope())
        throw Error("权限已变化，请重新核对规则。");
      const view = await api<Preview>(endpoint + "?preview=" + rule.id, {
        headers: {
          "X-Feature-Version": boot.capabilities.feature_state.version,
        },
      });
      if (view.revision !== rule.revision)
        throw Error("规则已变化，请重新预览。");
      if (view.items.length) setPreview({ rule, view });
      else
        setMessage(
          view.remaining
            ? "暂无需要处理的匹配笔记。已排队或已处理的版本不会重复提交。"
            : "本规则今日已达到分析上限。",
        );
    });
  return (
    <section className="automation-settings">
      <header>
        <h3>自动整理规则</h3>
        {canManage && (
          <button
            className="secondary"
            disabled={busy || !providers.length}
            onClick={() => {
              setError("");
              setForm({
                ...empty,
                source_folder_id:
                  roots.find((r) => r.code === "inbox")?.root_folder_id || "",
                provider_id:
                  providers.find((p) => verified(p.id))?.id ||
                  providers[0]?.id ||
                  "",
              });
              setOpen(true);
            }}
          >
            新建规则
          </button>
        )}
      </header>
      {!open && <ErrorMessage message={error} retry={() => void act()} />}
      {message && (
        <p role="status">
          {message} <Link to="/activity">后台任务</Link>
        </p>
      )}
      {rules &&
        (!canManage ? (
          <p>请在服务电脑管理自动整理规则。</p>
        ) : !rules.ai ? (
          <p>
            AI 调用已关闭。
            {onEnable ? (
              <button type="button" disabled={saving || busy} onClick={() => onEnable("ai")}>
                开启 AI 调用
              </button>
            ) : (
              <Link to="/settings/features?feature=ai">前往开启</Link>
            )}
          </p>
        ) : !rules.verified.length ? (
          <p>
            先配置服务并通过连接测试。<Link to="/settings/ai">服务连接</Link>
          </p>
        ) : !rules.automation ? (
          <p>
            自动整理尚未开启，已保存的规则不会运行。
            {onEnable ? (
              <button type="button" disabled={saving || busy} onClick={() => onEnable("automation")}>
                开启自动整理
              </button>
            ) : (
              <Link to="/settings/features?feature=ai">前往开启</Link>
            )}
          </p>
        ) : (
          <p className="inline-note">
            匹配笔记保存后静置 15 秒再分析。已手动确定位置的笔记不会自动移动。
            <Link to="/organize">查看整理记录</Link>
          </p>
        ))}
      {rules?.items.map((r) => (
        <article key={r.id}>
          <header>
            <strong>{r.name}</strong>
            <span className="tag">
              {r.approved ? "已启用" : r.enabled ? "待重新确认" : "已暂停"}
            </span>
          </header>
          {describe(fields(r)).map((line) => (
            <div className="inline-note" key={line}>
              {line}
            </div>
          ))}
          {!verified(r.provider_id) && (
            <p className="inline-note">请编辑规则更换服务，或先验证原服务。</p>
          )}
          {canManage && (
            <div className="action-row">
              {(!r.enabled || !r.approved) && (
                <button
                  className="secondary"
                  disabled={busy || !ready(r.provider_id)}
                  onClick={() => save({ ...fields(r), enabled: true })}
                >
                  {r.enabled ? "重新确认" : "启用规则"}
                </button>
              )}
              {r.enabled && (
                <button
                  className="secondary"
                  disabled={busy}
                  onClick={() => save({ ...fields(r), enabled: false })}
                >
                  暂停规则
                </button>
              )}
              <button
                className="text-button"
                disabled={busy}
                onClick={() => {
                  setError("");
                  setForm({
                    ...empty,
                    ...fields(r),
                    target_folder_id: r.target_folder_id || "",
                    keywords: r.keywords_json.join("，"),
                    tag_names: r.tag_names_json.join("，"),
                  });
                  setOpen(true);
                }}
              >
                编辑规则
              </button>
              {r.approved && (
                <button
                  className="text-button"
                  disabled={busy}
                  onClick={() => review(r)}
                >
                  预览匹配笔记
                </button>
              )}
            </div>
          )}
        </article>
      ))}
      {preview && (
        <Modal
          title="核对已有笔记"
          onClose={() => setPreview(undefined)}
          footer={
            <>
              <button
                className="secondary"
                onClick={() => setPreview(undefined)}
              >
                取消
              </button>
              <button
                className="primary"
                disabled={busy}
                onClick={() =>
                  void act(async () => {
                    setPreview(undefined);
                    const result = await write(
                      endpoint + "/" + preview.rule.id + "/run",
                      { edit_token: preview.view.edit_token },
                    );
                    setMessage(
                      `已排队 ${result.queued} 篇。未完成的笔记可重新预览后再试。`,
                    );
                  })
                }
              >
                确认处理 {preview.view.items.length} 篇
              </button>
            </>
          }
        >
          <h3>{preview.rule.name}</h3>
          {describe(fields(preview.rule)).map((line) => (
            <p className="inline-note" key={line}>
              {line}
            </p>
          ))}
          <p>
            以下笔记将发送至所选服务。今日剩余 {preview.view.remaining}{" "}
            篇，每次最多 20 篇。
          </p>
          <ol>
            {preview.view.items.map((n) => (
              <li key={n.id}>
                {n.title || "无标题笔记"} · 版本 {n.revision}
              </li>
            ))}
          </ol>
        </Modal>
      )}
      {open && (
        <Modal
          title={form.id ? "编辑规则" : "新建规则"}
          onClose={() => setOpen(false)}
          footer={
            <>
              <button
                className="secondary"
                disabled={busy}
                onClick={() => setOpen(false)}
              >
                取消
              </button>
              <button
                form="automation-form"
                type="submit"
                className="primary"
                disabled={
                  busy ||
                  !canManage ||
                  (form.enabled && !ready(form.provider_id))
                }
              >
                {busy ? "正在保存" : "保存规则"}
              </button>
            </>
          }
        >
          <form
            id="automation-form"
            className="rule-form"
            onSubmit={(e) => {
              e.preventDefault();
              save({
                ...form,
                name: form.name.trim(),
                target_folder_id:
                  form.mode === "organize" ? form.target_folder_id : null,
                keywords: words(form.keywords),
                tag_names:
                  form.mode === "organize" ? words(form.tag_names) : [],
              });
            }}
          >
            <ErrorMessage message={error} />
            <label>
              规则名称
              <input
                className="form-input"
                required
                maxLength={128}
                value={form.name}
                onChange={(e) => setForm({ ...form, name: e.target.value })}
              />
            </label>
            <label>
              来源文件夹
              <select
                className="form-input"
                required
                aria-label="规则来源文件夹"
                value={form.source_folder_id}
                onChange={(e) =>
                  setForm({ ...form, source_folder_id: e.target.value })
                }
              >
                <option value="">选择来源目录</option>
                {folders.map((f) => (
                  <option key={f.id} value={f.id}>
                    {f.label}
                  </option>
                ))}
              </select>
            </label>
            <label>
              使用的 AI 服务
              <select
                className="form-input"
                required
                aria-label="规则使用的 AI 服务"
                value={form.provider_id}
                onChange={(e) =>
                  setForm({ ...form, provider_id: e.target.value })
                }
              >
                <option value="">选择服务</option>
                {providers.map((p) => (
                  <option key={p.id} value={p.id}>
                    {provider(p.id)} · {verified(p.id) ? "已验证" : "待验证"}
                  </option>
                ))}
              </select>
            </label>
            <label>
              匹配关键词
              <input
                className="form-input"
                placeholder="用逗号分隔，全部命中才处理；建议模式可留空"
                required={form.mode === "organize"}
                value={form.keywords}
                onChange={(e) => setForm({ ...form, keywords: e.target.value })}
              />
            </label>
            <label>
              处理方式
              <select
                className="form-input"
                aria-label="规则处理方式"
                value={form.mode}
                onChange={(e) =>
                  setForm({ ...form, mode: e.target.value as Rule["mode"] })
                }
              >
                <option value="suggest">只生成建议，由我确认</option>
                <option value="organize">按明确关键词移动到指定目录</option>
              </select>
            </label>
            {form.mode === "organize" && (
              <>
                <label>
                  目标文件夹
                  <select
                    className="form-input"
                    required
                    aria-label="规则目标文件夹"
                    value={form.target_folder_id}
                    onChange={(e) =>
                      setForm({ ...form, target_folder_id: e.target.value })
                    }
                  >
                    <option value="">选择已有目录</option>
                    {folders
                      .filter(
                        (f) =>
                          f.id !== form.source_folder_id &&
                          f.id !==
                            roots.find((r) => r.code === "inbox")
                              ?.root_folder_id &&
                          !data!.folders.some(
                            (row) => row.id === f.id && row.section === "inbox",
                          ),
                      )
                      .map((f) => (
                        <option key={f.id} value={f.id}>
                          {f.label}
                        </option>
                      ))}
                  </select>
                </label>
                <label>
                  追加标签
                  <input
                    className="form-input"
                    value={form.tag_names}
                    placeholder="用逗号分隔，已有标签保留"
                    onChange={(e) =>
                      setForm({ ...form, tag_names: e.target.value })
                    }
                  />
                </label>
              </>
            )}
            <label>
              每日分析篇数上限
              <input
                className="form-input"
                type="number"
                min={1}
                max={100}
                value={form.daily_limit}
                onChange={(e) =>
                  setForm({ ...form, daily_limit: Number(e.target.value) })
                }
              />
            </label>
            <label className="checkline">
              <input
                type="checkbox"
                checked={form.enabled}
                disabled={!form.enabled && !ready(form.provider_id)}
                onChange={(e) =>
                  setForm({ ...form, enabled: e.target.checked })
                }
              />
              启用规则，将匹配笔记发送到所选 AI 服务
            </label>
            {!ready(form.provider_id) && (
              <p className="inline-note">
                请先开启 AI
                调用和自动整理，并验证所选服务。当前可保存为暂停状态。
              </p>
            )}
          </form>
        </Modal>
      )}
    </section>
  );
}

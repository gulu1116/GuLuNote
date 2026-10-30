import { useEffect, useState } from "react";
import { api, write } from "../data/server";
import { useLibrary } from "../data/context";
import { folderPath } from "../lib/domain";
import { type Provider, providerReady } from "../lib/providers";
import { ErrorMessage } from "./Primitives";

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

export function AutoRules() {
  const { data } = useLibrary();
  const [items, setItems] = useState<Rule[]>([]),
    [providers, setProviders] = useState<Provider[]>([]),
    [roots, setRoots] = useState<Root[]>([]);
  const [form, setForm] = useState(empty),
    [open, setOpen] = useState(false),
    [canManage, setCanManage] = useState(false);
  const [error, setError] = useState(""),
    [message, setMessage] = useState(""),
    [busy, setBusy] = useState(false);
  const load = async () => {
    const [r, p, s] = await Promise.all([
      api<{ items: Rule[]; can_manage: boolean }>("/ai/organization/rules"),
      api<{ items: Provider[] }>("/providers"),
      api<{ items: Root[] }>("/sections"),
    ]);
    setItems(r.items);
    setCanManage(r.can_manage);
    setProviders(p.items);
    setRoots(s.items);
  };
  useEffect(() => {
    void load().catch((e) => setError(e.message));
  }, []);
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
  const act = async (action: () => Promise<void>) => {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      await action();
      await load();
    } catch (e) {
      setError((e as Error).message);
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
  return (
    <details className="automation-settings">
      <summary>自动整理规则</summary>
      <p>
        规则默认关闭。启用后，匹配笔记保存并静置 15
        秒再分析；手动确定的位置不会自动移动。
      </p>
      <ErrorMessage message={error} />
      {message && <p role="status">{message}</p>}
      {!canManage && <p>请在服务电脑管理自动整理规则。</p>}
      {items.map((r) => (
        <article className="file-row" key={r.id}>
          <div>
            <h3>{r.name}</h3>
            <p>
              {r.enabled ? "已启用" : "已暂停"} ·{" "}
              {r.mode === "suggest" ? "只生成建议" : "按明确规则移动"} ·
              每日最多创建 {r.daily_limit} 篇分析任务
            </p>
          </div>
          <div className="action-row">
            <button
              className="secondary"
              disabled={busy || !canManage}
              onClick={() =>
                void act(async () => {
                  await write("/ai/organization/rules", {
                    ...fields(r),
                    enabled: !r.enabled,
                  });
                  setMessage(
                    r.enabled
                      ? "规则已暂停，旧任务已停止。"
                      : "规则已启用，只处理之后保存的匹配笔记。",
                  );
                })
              }
            >
              {r.enabled ? "暂停规则" : "启用规则"}
            </button>
            <button
              className="text-button"
              disabled={busy || !canManage}
              onClick={() => {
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
            <button
              className="text-button"
              disabled={busy || !canManage || !r.enabled}
              onClick={() =>
                void act(async () => {
                  const result = await write(
                    `/ai/organization/rules/${r.id}/run`,
                  );
                  setMessage(
                    `已排队 ${result.queued} 篇，进度可在后台任务查看。未匹配或手动确定位置的笔记会保留。`,
                  );
                })
              }
            >
              处理已有匹配笔记
            </button>
          </div>
        </article>
      ))}
      {!open && (
        <button
          className="secondary"
          disabled={!canManage}
          onClick={() => {
            setForm({
              ...empty,
              source_folder_id:
                roots.find((r) => r.code === "inbox")?.root_folder_id || "",
              provider_id:
                providers.find((p) => providerReady(p, false))?.id || "",
            });
            setOpen(true);
          }}
        >
          新建规则
        </button>
      )}
      {open && (
        <form
          className="rule-form"
          onSubmit={(e) => {
            e.preventDefault();
            void act(async () => {
              await write("/ai/organization/rules", {
                ...form,
                id: form.id || null,
                target_folder_id:
                  form.mode === "organize" ? form.target_folder_id : null,
                keywords: form.keywords
                  .split(/[，,\n]/)
                  .map((s) => s.trim())
                  .filter(Boolean),
                tag_names: form.tag_names
                  .split(/[，,\n]/)
                  .map((s) => s.trim())
                  .filter(Boolean),
              });
              setOpen(false);
              setMessage("规则已保存。");
            });
          }}
        >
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
              aria-label="规则来源文件夹"
              value={form.source_folder_id}
              onChange={(e) =>
                setForm({ ...form, source_folder_id: e.target.value })
              }
            >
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
                  {p.display_name} · {p.model || "模拟"}
                </option>
              ))}
            </select>
          </label>
          <label>
            匹配关键词
            <input
              className="form-input"
              placeholder="用逗号分隔，全部命中才处理；建议模式可留空"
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
              onChange={(e) => setForm({ ...form, enabled: e.target.checked })}
            />
            启用规则，将匹配笔记发送到所选 AI 服务
          </label>
          <div className="action-row">
            <button className="primary" disabled={busy || !canManage}>
              {busy ? "正在保存" : "保存规则"}
            </button>
            <button
              type="button"
              className="secondary"
              onClick={() => setOpen(false)}
            >
              取消
            </button>
          </div>
        </form>
      )}
    </details>
  );
}

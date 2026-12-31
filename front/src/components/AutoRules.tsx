import { secondaryButton, textButton } from "./buttons";
import { formSubmit, fixedSelect, checkbox, selectOption } from "./options";
import { ask } from "../lib/confirm";
import { type ReactNode, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import "../styles/automation.css";
import { api, write, connect, recoveryScope, libraryScope } from "../data/session";
import { scopeKey } from "../data/operations";
import { useAccessView } from "../hooks/access-view";
import { useLibrary } from "../data/context";
import { readSections, rootFolderId, type SectionRoot } from "../data/sections";
import { sectionNames } from "../data/types";
import { folderPath } from "../lib/domain";
import { type Provider, watchProviders } from "../lib/providers";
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
  onEnable: (scope: "ai" | "automation") => void;
  saving: boolean;
}) {
  const { data } = useLibrary();
  const [rules, setRules] = useState<Listing>(),
    [providers, setProviders] = useState<Provider[]>([]),
    [roots, setRoots] = useState<SectionRoot[]>([]);
  const { current } = useAccessView(endpoint);
  const library = libraryScope();
  const [drafts, setDrafts] = useState(() => new Map<string, typeof empty>());
  const form = rules?.can_manage ? drafts.get(library) : undefined;
  function setForm(next?: typeof empty) {
    setDrafts((old) => {
      // A late save may retire only the draft that was actually submitted.
      if (!next && old.get(library) !== form) return old;
      const changes = new Map(old);
      if (next) changes.set(library, next);
      else changes.delete(library);
      return changes;
    });
  }
  const [preview, setPreview] = useState<{ rule: Rule; view: Preview }>();
  const [error, setError] = useState(""),
    [message, setMessage] = useState(""),
    [busy, setBusy] = useState(false);
  useLayoutEffect(() => {
    setRules(undefined);
    setProviders([]);
    setRoots([]);
    setPreview(undefined);
    setError("");
    setMessage("");
    setBusy(false);
  }, [current]);
  const pending = useRef(
    new Map<string, { owner: typeof current; request: Promise<unknown> }>(),
  );
  const generation = useRef(0);
  const load = async () => {
    if (!current()) return;
    const run = ++generation.current;
    const valid = () => run === generation.current && current();
    // Returning to a library must not offer the same draft for submission twice.
    const previous = pending.current.get(library);
    if (previous && previous.owner !== current) {
      await previous.request.catch((e: Error) => {
        if (valid()) setError(e.message);
      });
      if (!valid()) return;
    }
    try {
      const [r, p, s] = await Promise.all([
        api<Listing>(endpoint),
        api<{ items: Provider[] }>("/providers"),
        readSections(),
        connect(),
      ]);
      if (!valid()) return;
      setRules(r);
      setProviders(p.items);
      setRoots(s.items);
    } catch (e) {
      if (valid()) throw e;
    }
  };
  const refresh = () => void load().catch((e) => setError(e.message));
  useEffect(() => watchProviders(refresh, generation), [current]);
  const canManage = rules?.can_manage;
  const verified = useMemo(() => new Set(rules?.verified), [rules]);
  const services = useMemo(() => {
    const names = new Map<string, string>();
    for (const p of providers) {
      if (names.has(p.id)) continue;
      const label = [p.display_name, p.kind === "mock" ? "模拟服务" : p.model];
      names.set(p.id, label.filter(Boolean).join(" · "));
    }
    return names;
  }, [providers]);
  const ready = (id: string) => rules?.automation && verified.has(id);
  const inbox = rootFolderId(roots, "inbox");
  const owner = data!.taskScope;
  const folders = owner && scopeKey(owner) !== library ? [] : data!.folders;
  const source = form?.source_folder_id;
  const options = useMemo(() => {
    const names = new Map<string, string>();
    const source_folder_id: ReactNode[] = [], target_folder_id: ReactNode[] = [];
    const excluded = new Set([source, inbox]);
    for (const f of folders) if (f.section === "inbox") excluded.add(f.id);
    function add(id: string, label: string) {
      if (!names.has(id)) names.set(id, label);
      if (source === undefined) return;
      const option = selectOption(id, label);
      source_folder_id.push(option);
      if (!excluded.has(id)) target_folder_id.push(option);
    }
    for (const r of roots) add(r.root_folder_id, sectionNames[r.code]);
    for (const f of folders) add(f.id, folderPath(folders, f.id, f.section));
    return { names, source_folder_id, target_folder_id };
  }, [folders, roots, inbox, source]);
  const folderInput = (
    field: "source_folder_id" | "target_folder_id", label: string, placeholder: string,
  ) => form && (
    <label>
      {label}
      <select
        className="form-input"
        required
        aria-label={"规则" + label}
        value={form[field]}
        onChange={(e) => setForm({ ...form, [field]: e.target.value })}
      >
        <option value="">{placeholder}</option>
        {options[field]}
      </select>
    </label>
  );
  const act = async (action?: () => Promise<void>) => {
    if (!current()) return;
    setBusy(true);
    setError("");
    setMessage("");
    try {
      await action?.();
      await load();
    } catch (e) {
      if (!current()) return;
      setError((e as Error).message);
      if (action) refresh();
    } finally {
      if (current()) setBusy(false);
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
  const folder = (id: string) => options.names.get(id) || "原目录不可用";
  const provider = (id: string) => services.get(id) ?? "服务已移除";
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
      const request = write(endpoint, { ...row, id: row.id || null });
      pending.current.set(library, { owner: current, request });
      try {
        await request;
      } finally {
        pending.current.delete(library);
      }
      setForm(undefined);
      if (!current()) return;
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
      if (!current()) return;
      const view = await api<Preview>(endpoint + "?preview=" + rule.id, {
        headers: {
          "X-Feature-Version": boot.capabilities.feature_state.version,
        },
      });
      if (!current()) return;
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
        {canManage &&
          secondaryButton(
            "新建规则",
            () => {
              setError("");
              setForm({
                ...empty,
                source_folder_id: inbox || "",
                provider_id:
                  providers.find((p) => verified.has(p.id))?.id ||
                  providers[0]?.id ||
                  "",
              });
            },
            busy || !providers.length,
          )}
      </header>
      {!form && <ErrorMessage message={error} retry={() => void act()} />}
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
            <button type="button" disabled={saving || busy} onClick={() => onEnable("ai")}>
              开启 AI 调用
            </button>
          </p>
        ) : !rules.verified.length ? (
          <p>
            先配置服务并通过连接测试。<Link to="/settings/ai">服务连接</Link>
          </p>
        ) : !rules.automation ? (
          <p>
            自动整理尚未开启，已保存的规则不会运行。
            <button type="button" disabled={saving || busy} onClick={() => onEnable("automation")}>
              开启自动整理
            </button>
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
          {!verified.has(r.provider_id) && (
            <p className="inline-note">请编辑规则更换服务，或先验证原服务。</p>
          )}
          {canManage && (
            <div className="action-row">
              {(!r.enabled || !r.approved) &&
                secondaryButton(
                  r.enabled ? "重新确认" : "启用规则",
                  () => save({ ...fields(r), enabled: true }),
                  busy || !ready(r.provider_id),
                )}
              {r.enabled &&
                secondaryButton(
                  "暂停规则",
                  () => save({ ...fields(r), enabled: false }),
                  busy,
                )}
              {textButton(
                "编辑规则",
                () => {
                  setError("");
                  setForm({
                    ...fields(r),
                    target_folder_id: r.target_folder_id || "",
                    keywords: r.keywords_json.join("，"),
                    tag_names: r.tag_names_json.join("，"),
                  });
                },
                busy,
              )}
              {r.approved && textButton("预览匹配笔记", () => review(r), busy)}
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
              {secondaryButton("取消", () => setPreview(undefined))}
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
                    if (!current()) return;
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
      {form && (
        <Modal
          title={form.id ? "编辑规则" : "新建规则"}
          onClose={() => setForm(undefined)}
          footer={
            <>
              {secondaryButton("取消", () => setForm(undefined), busy)}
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
            onSubmit={formSubmit(() => {
              save({
                ...form,
                name: form.name.trim(),
                target_folder_id:
                  form.mode === "organize" ? form.target_folder_id : null,
                keywords: words(form.keywords),
                tag_names:
                  form.mode === "organize" ? words(form.tag_names) : [],
              });
            })}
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
            {folderInput("source_folder_id", "来源文件夹", "选择来源目录")}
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
                    {provider(p.id)} · {verified.has(p.id) ? "已验证" : "待验证"}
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
              {fixedSelect(
                {
                  suggest: "只生成建议，由我确认",
                  organize: "按明确关键词移动到指定目录",
                },
                form.mode,
                (next) => setForm({ ...form, mode: next }),
                { className: "form-input", "aria-label": "规则处理方式" },
              )}
            </label>
            {form.mode === "organize" && (
              <>
                {folderInput("target_folder_id", "目标文件夹", "选择已有目录")}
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
              {checkbox(
                form.enabled,
                (enabled) => setForm({ ...form, enabled }),
                !form.enabled && !ready(form.provider_id),
              )}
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

import {
  menuItem,
  primaryButton,
  secondaryButton,
  textButton,
} from "./buttons";
import { formSubmit, bindValue, checkbox, selectOption } from "./options";
import { useEffect, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { waitForJob } from "../data/jobs";
import { api, connect, write } from "../data/session";
import { useAccessView } from "../hooks/access-view";
import "../styles/providers.css";
import { AnchoredMenu, ErrorMessage, Icon, Modal } from "./Primitives";
import { CodexAccount } from "./CodexAccount";
import { aiErrorMessage } from "../lib/ai-errors";
import {
  type Provider,
  providerStatus,
  providerReady,
  providerEvent,
  rememberProvider,
  savedProvider,
  aiPhase,
} from "../lib/providers";
import { discard, confirmDanger } from "../lib/confirm";
const empty = {
  id: "",
  name: "API 服务",
  endpoint: "",
  model: "",
  key: "",
  kind: "openai_compatible_chat_completions",
  agent: false,
};
type ProviderProps = {
  enabled: boolean;
  saving: boolean;
  onEnable: () => void;
  onDirtyChange: (dirty: boolean) => void;
};

export function ProviderSettings(props: ProviderProps) {
  const { access, current } = useAccessView("providers");
  // Keep unfinished entries only in memory, for the lifetime of this settings tab.
  const [drafts, setDrafts] = useState(() => new Map<string, typeof empty>());
  const [pending] = useState(() => new Map<string, Promise<void>>());
  function setForm(value?: typeof empty, submitted?: typeof empty) {
    setDrafts((previous) => {
      const next = new Map(previous);
      const editing = previous.get(access);
      if (submitted && editing && editing !== submitted) {
        // Acknowledge the saved ID and key without discarding more recent input.
        next.set(access, {
          ...editing,
          id: value?.id ?? submitted.id,
          key: !value && editing.key === submitted.key ? "" : editing.key,
        });
      } else if (value) next.set(access, value);
      else next.delete(access);
      return next;
    });
  }
  return (
    <ProviderPanel
      key={access}
      {...props}
      access={access}
      current={current}
      pending={pending}
      draft={drafts.get(access)}
      setForm={setForm}
    />
  );
}

function ProviderPanel({
  enabled, saving, onEnable, onDirtyChange, access, current, pending, draft, setForm,
}: ProviderProps & {
  access: string;
  current: () => boolean;
  pending: Map<string, Promise<void>>;
  draft?: typeof empty;
  setForm: (value?: typeof empty, submitted?: typeof empty) => void;
}) {
  const [items, setItems] = useState<Provider[]>([]),
    [local, setLocal] = useState(false),
    [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [message, setMessage] = useState(""),
    [job, setJob] = useState("");
  const form = draft ?? empty;
  const showForm = !!draft && local;
  const [selected, setSelected] = useState("");
  const [menu, setMenu] = useState<HTMLElement | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const returnTo = params.get("returnTo");
  const original = items.find((p) => p.id === form.id);
  const formDirty =
    !!form.key ||
    form.name !== (original?.display_name ?? empty.name) ||
    form.endpoint !== (original?.endpoint ?? "") ||
    form.model !== (original?.model ?? "") ||
    form.agent !==
      (original ? !!original.parameters_json.agent_mode : empty.agent);
  useEffect(() => {
    onDirtyChange(showForm && formDirty);
    return () => onDirtyChange(false);
  }, [showForm, formDirty, onDirtyChange]);
  const load = async () => {
    if (!current()) return;
    const [r, b] = await Promise.all([
      api<{ items: Provider[] }>("/providers"),
      connect(),
    ]);
    if (!current()) return;
    setItems(r.items);
    setSelected((old) => {
      if (!r.items.length) return "";
      if (r.items.some((p) => p.id === old)) return old;
      const saved = savedProvider();
      return (r.items.find((p) => p.id === saved) || r.items[0]).id || "";
    });
    setLocal(b.capabilities.management);
    setLoaded(true);
    return r.items;
  };
  useEffect(() => {
    // On a quick return, wait for the earlier account change before allowing a retry.
    const previous = pending.get(access);
    void (previous ? previous.then(load, load) : load()).catch((e) => setError(e.message));
  }, []);
  useEffect(() => {
    if (enabled && local && !draft && params.get("add") === "api") setForm(empty);
  }, [enabled, local]);
  const act = async (fn: () => Promise<void>, refresh = true) => {
    if (!current() || pending.has(access)) return;
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const work = fn();
      pending.set(access, work);
      await work;
    } catch (e) {
      refresh = true;
      setMessage("");
      setError((e as Error).message);
    } finally {
      pending.delete(access);
      if (!current()) return;
      if (refresh) await load().catch((e) => setError(e.message));
      if (!current()) return;
      window.dispatchEvent(new Event(providerEvent));
      setBusy(false);
      setJob("");
    }
  };
  const closeForm = async () => {
    if (
      busy ||
      (formDirty && !(await discard("放弃尚未保存的配置？", "放弃配置")))
    )
      return;
    if (!current()) return;
    setError("");
    setForm();
  };
  const edit = (p: Provider) => {
    setForm({
      id: p.id,
      name: p.display_name,
      endpoint: p.endpoint,
      model: p.model,
      key: "",
      kind: p.kind,
      agent: !!p.parameters_json.agent_mode,
    });
  };
  const saveModel = async (p: Provider, model: string) => {
    if (!current()) return;
    await write(
      `/providers/${p.id}`,
      {
        expected_revision: p.revision,
        display_name: p.display_name,
        kind: p.kind,
        endpoint: p.endpoint,
        model,
        parameters: p.parameters_json,
      },
      "PUT",
    );
    // Automatic model selection also uses this path, outside a manual action.
    await load();
  };
  const runTest = async (p: Provider, agent_test = false) => {
    if (!current()) return;
    setMessage(
      agent_test
        ? "正在测试知识库能力：搜索、读取和引用固定测试资料。"
        : "正在测试连接，只发送固定测试文字。",
    );
    const r = await write(`/providers/${p.id}/test`, {
      expected_revision: p.revision,
      agent_test,
    });
    if (!current()) return;
    setJob(r.job_id);
    await waitForJob(r.job_id, {
      current,
      timeoutMs: 300000,
      timeoutMessage: "测试仍在后台运行，可到后台任务查看。",
      failure: (job) => aiErrorMessage(job.last_error || job.state),
      progress: (phase) =>
        setMessage((agent_test ? "知识库能力测试" : "连接测试") + "：" + aiPhase(phase)),
    });
    if (!current()) return;
    setMessage(
      agent_test
        ? "知识库能力测试通过：搜索、读取与引用均已完成。"
        : "连接测试通过。",
    );
    rememberProvider(p.id);
    // A successful basic test changes the list of verified providers.
    await connect();
  };
  const test = (p: Provider, agent = false) => act(() => runTest(p, agent));
  const openAssistant = (p: Provider) => {
    if (!current()) return;
    rememberProvider(p.id);
    // An explicit start from account settings always starts that account's topic.
    navigate(`/assistant?account=${encodeURIComponent(p.id)}`);
  };
  const setup = (p: Provider) =>
    act(async () => {
      if (!p.verified) await runTest(p);
      if (p.parameters_json.agent_mode && !p.agent_verified)
        await runTest(p, true);
      openAssistant(p);
    });
  const createCodex = async () => {
    const used = new Set(items.map((p) => p.display_name));
    let number = 1;
    while (used.has("Codex 账号 " + number)) number++;
    const p = await write("/providers", {
      display_name: "Codex 账号 " + number,
      kind: "codex",
      model: "",
      endpoint: "",
      parameters: { agent_mode: true },
    });
    if (!current()) throw Error("权限已变化，请重新确认");
    rememberProvider(p.id);
    setSelected(p.id);
    return p;
  };
  const p = items.find((item) => item.id === selected);
  const codex = !p || p.kind === "codex";
  const ready = providerReady(p);
  const actions = p && (
    <div className="action-row">
      {ready
        ? primaryButton("开始提问", () => openAssistant(p), busy)
        : !!p.model &&
          (codex || p.key_configured) &&
          primaryButton("验证并开始提问", () => void setup(p), busy || !local)}
      {p.kind === "mock" &&
        secondaryButton("测试连接", () => void test(p), busy || !local)}
      {p.model && <span className="inline-note">{providerStatus(p)}</span>}
    </div>
  );
  const choose = (id: string) => {
    setSelected(id);
    setMessage("");
    setError("");
  };
  const more = p && local && (
    <>
      <button
        aria-label="管理此服务"
        title="管理此服务"
        aria-expanded={!!menu}
        aria-haspopup="menu"
        className="service-more"
        disabled={busy}
        onClick={(e) => setMenu(e.currentTarget)}
      >
        <Icon name="more" />
      </button>
      {menu && (
        <AnchoredMenu
          anchor={menu}
          label="服务操作"
          onClose={() => setMenu(null)}
        >
          {p.kind !== "mock" && menuItem("编辑配置", () => edit(p))}
          {enabled && !!p.model && p.kind !== "mock" && (
            <>
              {menuItem("测试连接", () => void test(p))}
              {!!p.parameters_json.agent_mode &&
                menuItem(
                  "测试知识库能力",
                  () => void test(p, true),
                  !p.verified,
                )}
            </>
          )}
          {p.key_configured && (
            <button
              role="menuitem"
              className="danger"
              onClick={async () => {
                if (
                  await confirmDanger(
                    "清除密钥",
                    "清除「" +
                      p.display_name +
                      "」的 API Key？之后需要重新填写。",
                  )
                )
                  void act(async () => {
                    await write(`/providers/${p.id}/credentials`, {
                      expected_revision: p.revision,
                      action: "clear",
                    });
                  });
              }}
            >
              清除密钥
            </button>
          )}
          <button
            role="menuitem"
            className="danger"
            onClick={async () => {
              if (
                await confirmDanger(
                  "删除服务配置",
                  "删除「" + p.display_name + "」？相关请求会停止。",
                  "删除配置",
                )
              )
                void act(async () => {
                  await write(`/providers/${p.id}/delete`, {
                    expected_revision: p.revision,
                  });
                  if (current() && savedProvider() === p.id) rememberProvider();
                });
            }}
          >
            删除配置
          </button>
        </AnchoredMenu>
      )}
    </>
  );
  return (
    <div className="provider-settings">
      {returnTo &&
        [
          "/notes/",
          "/assistant",
          "/organize",
          "/knowledge",
          "/projects",
          "/planner",
        ].some((path) => returnTo.startsWith(path)) && (
          <button
            className="text-button service-return"
            onClick={() => navigate(returnTo)}
          >
            <Icon name="chevron-left" />
            {returnTo.startsWith("/notes/") ? "返回当前笔记" : "返回原来的操作"}
          </button>
        )}
      {!showForm && (
        <ErrorMessage
          message={error}
          retry={
            !loaded
              ? () =>
                  void load()
                    .then(() => setError(""))
                    .catch((e) => setError(e.message))
              : undefined
          }
        />
      )}
      {!loaded ? (
        !error && <p role="status">正在读取服务…</p>
      ) : (
        <>
          {!local && <p>请在运行 GuLuNote 的电脑上管理账号和密钥。</p>}
          {!enabled && (
            <section className="service-block ai-disabled">
              <div className="service-title">
                <span className="service-icon">
                  <Icon name="spark" />
                </span>
                <h3>AI 调用已关闭</h3>
              </div>
              <p>
                开启后可登录 Codex 或连接
                API。发送资料前会请你确认，自动整理需单独开启。
              </p>
              {local && primaryButton("开启 AI 调用", onEnable, saving)}
            </section>
          )}
          {(items.length > 1 || (items.length > 0 && !p)) && (
            <nav className="service-picker" aria-label="AI 服务列表">
              {items.map((item) => (
                <button
                  className="service-name"
                  key={item.id}
                  disabled={busy}
                  aria-current={item.id === selected ? "true" : undefined}
                  onClick={() => choose(item.id)}
                >
                  {item.display_name}
                </button>
              ))}
            </nav>
          )}
          {(p || (enabled && local)) && (
            <section className="service-block">
              <div className="service-title">
                <span className="service-icon">
                  <Icon name={codex ? "spark" : "layers"} />
                </span>
                <h3>
                  {codex && (!p || p.display_name === "Codex 账号 1")
                    ? "Codex"
                    : p?.display_name}
                </h3>
                {more}
              </div>
              {enabled &&
                (codex && local ? (
                  <CodexAccount
                    current={current}
                    key={p?.id || "new"}
                    provider={p}
                    create={createCodex}
                    disabled={busy}
                    act={act}
                    onModelSelect={saveModel}
                  >
                    {actions}
                  </CodexAccount>
                ) : (
                  p && (
                    <>
                      {p.kind === "mock" ? (
                        <p>本地模拟服务，不调用外部模型。</p>
                      ) : !local ? (
                        <p>{p.model || "尚未配置模型"}</p>
                      ) : !p.key_configured ? (
                        secondaryButton("填写 API Key", () => edit(p), busy)
                      ) : (
                        <APIModel
                          key={p.id + p.revision}
                          provider={p}
                          edit={() => edit(p)}
                          disabled={busy}
                          onSave={(m) => act(() => saveModel(p, m), false)}
                        >
                          {actions}
                        </APIModel>
                      )}
                      {(p.kind === "mock" || !local) && actions}
                    </>
                  )
                ))}
              {message && <p role="status">{message}</p>}
              {job && (
                <div className="action-row">
                  {secondaryButton(
                    "停止测试",
                    () =>
                      void write(`/jobs/${job}/cancel`).catch((e) =>
                        setError(e.message),
                      ),
                  )}
                  {textButton("查看后台任务", () => navigate("/activity"))}
                </div>
              )}
            </section>
          )}
          {local && enabled && (
            <div className="service-additions">
              <button
                className="secondary"
                disabled={busy}
                onClick={() => {
                  setForm(empty);
                  setError("");
                }}
              >
                <Icon name="plus" />
                添加 API 服务
              </button>
              {p && (!codex || !!p.model) && (
                <button
                  className="secondary"
                  disabled={busy}
                  onClick={() => choose("")}
                >
                  <Icon name="plus" />
                  添加 Codex 账号
                </button>
              )}
            </div>
          )}
        </>
      )}
      {showForm && (
        <Modal
          title={form.id ? "编辑服务配置" : "添加 API 服务"}
          onClose={closeForm}
          footer={
            <>
              <button
                type="button"
                className="secondary"
                disabled={busy}
                onClick={closeForm}
              >
                取消
              </button>
              <button
                type="submit"
                form="provider-form"
                className="primary"
                disabled={busy || !local || !formDirty}
              >
                {busy ? "正在保存…" : "保存服务配置"}
              </button>
            </>
          }
        >
          <ErrorMessage message={error} />
          <form
            id="provider-form"
            className="provider-form"
            onSubmit={formSubmit(() => {
              void act(async () => {
                const secret = form.key.trim();
                if (form.key && !/^[!-~]+$/.test(secret))
                  throw Error("请仅粘贴 API Key，不要包含空格、前缀或换行。");
                // An acknowledged creation is still an edit if the follow-up list failed.
                const target = form.id && !original
                  ? (await load())?.find((p) => p.id === form.id)
                  : original;
                if (!current()) return;
                if (form.id && !target) throw Error("请先选择模型配置");
                const p = await write(
                  target ? `/providers/${target.id}` : "/providers",
                  {
                    display_name: form.name.trim() || "API 服务",
                    kind: form.kind,
                    endpoint: form.kind === "codex" ? "" : form.endpoint.trim(),
                    model: form.model.trim(),
                    parameters: {
                      ...target?.parameters_json,
                      agent_mode: form.agent,
                    },
                    ...(target ? { expected_revision: target.revision } : {}),
                  },
                  target ? "PUT" : "POST",
                );
                const saved = { ...form, id: p.id };
                if (secret) {
                  setForm(saved, form);
                  if (!current()) return;
                  await write(`/providers/${p.id}/credentials`, {
                    expected_revision: p.revision,
                    action: "set",
                    secret,
                  });
                }
                setForm(undefined, secret ? saved : form);
                if (!current()) return;
                rememberProvider(p.id);
                setSelected(p.id);
                setMessage("配置已保存");
              });
            })}
          >
            <label>
              服务名称
              <input
                className="form-input"
                aria-label="服务名称"
                value={form.name}
                onChange={(e) => setForm({ ...form, name: e.target.value })}
              />
            </label>
            {form.kind !== "codex" && (
              <>
                <label>
                  HTTPS API 基础地址
                  <input
                    autoFocus
                    className="form-input"
                    aria-label="HTTPS API 地址"
                    type="url"
                    placeholder="例如 https://api.openai.com/v1"
                    required
                    value={form.endpoint}
                    onChange={(e) =>
                      setForm({ ...form, endpoint: e.target.value })
                    }
                  />
                </label>
                <p className="inline-note">
                  支持兼容 OpenAI 的服务，可粘贴完整的 /chat/completions 地址。
                  {original?.key_configured && "更换地址后需重新填写密钥。"}
                </p>
                <label>
                  API Key
                  <input
                    className="form-input"
                    aria-label="API Key"
                    type="password"
                    required={!original?.key_configured}
                    autoComplete="off"
                    placeholder={
                      form.id
                        ? "留空保留已有密钥；更换地址需重填"
                        : "填写服务商提供的密钥"
                    }
                    value={form.key}
                    onChange={(e) => setForm({ ...form, key: e.target.value })}
                  />
                </label>
              </>
            )}
            <label>
              模型（选填）
              <input
                className="form-input"
                aria-label="模型"
                placeholder="可稍后从列表选择"
                value={form.model}
                onChange={(e) => setForm({ ...form, model: e.target.value })}
              />
            </label>
            <label className="checkline">
              {checkbox(form.agent, (agent) => setForm({ ...form, agent }))}
              允许在所选笔记中分步检索
            </label>
          </form>
        </Modal>
      )}
      {enabled && local && (
        <p className="service-note">验证只使用测试文字，不会发送你的笔记。</p>
      )}
    </div>
  );
}
function APIModel({
  provider: p,
  disabled,
  onSave,
  edit,
  children,
}: {
  provider: Provider;
  disabled: boolean;
  onSave: (model: string) => Promise<void>;
  edit: () => void;
  children: React.ReactNode;
}) {
  const [models, setModels] = useState<string[]>([]);
  const [value, setValue] = useState(p.model);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const load = async () => {
    setLoading(true);
    setError("");
    try {
      const r = await api<{ items: { model: string }[] }>(
        `/providers/${p.id}/models`,
      );
      const names = [...new Set(r.items.map((m) => m.model))];
      if (!names.length) throw Error("没有返回可用模型，请手动填写。");
      setModels(names);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  };
  const modelName = value.trim();
  const changed = modelName !== p.model;
  return (
    <>
      <div className="account-address">
        <span>{p.endpoint}</span>
        {textButton("编辑配置", edit, disabled)}
      </div>
      <ErrorMessage message={error} />
      <div className="action-row">
        <label>
          模型
          {models.length ? (
            <select
              className="form-input"
              aria-label={`选择模型 ${p.display_name}`}
              disabled={disabled}
              value={value}
              onChange={(e) => {
                const model = e.target.value;
                setValue(model);
                if (model && model !== p.model) void onSave(model);
              }}
            >
              <option value="" disabled>
                选择可用模型
              </option>
              {value && !models.includes(value) && (
                <option value={value}>{value}</option>
              )}
              {models.map((m) => selectOption(m, m))}
            </select>
          ) : (
            <input
              aria-label={`模型 ${p.display_name}`}
              className="form-input"
              placeholder="输入模型名称"
              disabled={disabled || loading}
              {...bindValue(value, setValue)}
            />
          )}
        </label>
        {models.length
          ? textButton("手动填写", () => setModels([]), disabled)
          : secondaryButton(
              loading ? "正在读取…" : "读取模型列表",
              () => void load(),
              disabled || loading,
            )}
        {changed &&
          primaryButton(
            "应用模型",
            () => void onSave(modelName),
            disabled || loading || !modelName,
          )}
      </div>
      {!changed && children}
    </>
  );
}

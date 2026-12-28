import { useEffect, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { api, connect, write } from "../data/server";
import "../styles/providers.css";
import { AnchoredMenu, ErrorMessage, Icon, Modal } from "./Primitives";
import { CodexAccount } from "./CodexAccount";
import { aiErrorMessage } from "../lib/ai-errors";
import { copyText } from "../lib/clipboard";
import {
  type Provider,
  providerStatus,
  providerReady,
  aiPhase,
} from "../lib/providers";
import { ask, discard } from "../lib/confirm";
const empty = {
  id: "",
  name: "API 服务",
  endpoint: "",
  model: "",
  key: "",
  kind: "openai_compatible_chat_completions",
  agent: false,
};
export function ProviderSettings({
  enabled,
  saving,
  onEnable,
  onDirtyChange,
}: {
  enabled: boolean;
  saving: boolean;
  onEnable: () => void;
  onDirtyChange: (dirty: boolean) => void;
}) {
  const [items, setItems] = useState<Provider[]>([]),
    [form, setForm] = useState(empty),
    [showForm, setShowForm] = useState(false),
    [local, setLocal] = useState(false),
    [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [message, setMessage] = useState(""),
    [job, setJob] = useState("");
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
    const [r, b] = await Promise.all([
      api<{ items: Provider[] }>("/providers"),
      connect(),
    ]);
    setItems(r.items);
    setSelected((old) =>
      r.items.some((p) => p.id === old)
        ? old
        : (
            r.items.find(
              (p) => p.id === localStorage.getItem("gulunote.provider"),
            ) || r.items[0]
          )?.id || "",
    );
    setLocal(b.capabilities.management);
    setLoaded(true);
  };
  useEffect(() => {
    void load().catch((e) => setError(e.message));
  }, []);
  useEffect(() => {
    if (enabled && local && params.get("add") === "api") setShowForm(true);
  }, [enabled, local]);
  const act = async (fn: () => Promise<void>) => {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      await fn();
    } catch (e) {
      setMessage("");
      setError((e as Error).message);
    } finally {
      await load().catch((e) => setError(e.message));
      window.dispatchEvent(new Event("gulunote:providers"));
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
    setShowForm(false);
    setError("");
    setForm(empty);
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
    setShowForm(true);
  };
  const saveModel = async (p: Provider, model: string) => {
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
    await load();
  };
  const runTest = async (p: Provider, agent_test = false) => {
    setMessage(
      agent_test
        ? "正在测试知识库能力：搜索、读取和引用固定测试资料。"
        : "正在测试连接，只发送固定测试文字。",
    );
    const r = await write(`/providers/${p.id}/test`, {
      expected_revision: p.revision,
      agent_test,
    });
    setJob(r.job_id);
    const deadline = Date.now() + 300000;
    while (Date.now() < deadline) {
      const j = await api(`/jobs/${r.job_id}`);
      if (j.state === "succeeded") {
        setMessage(
          agent_test
            ? "知识库能力测试通过：搜索、读取与引用均已完成。"
            : "连接测试通过。",
        );
        localStorage.setItem("gulunote.provider", p.id);
        // A successful basic test changes the list of verified providers.
        await connect();
        return;
      }
      if (["failed", "cancelled", "needs_confirmation"].includes(j.state))
        throw Error(aiErrorMessage(j.last_error || j.state));
      setMessage(
        (agent_test ? "知识库能力测试" : "连接测试") + "：" + aiPhase(j.phase),
      );
      await new Promise((resolve) => setTimeout(resolve, 700));
    }
    throw Error("测试仍在后台运行，可到后台任务查看。");
  };
  const test = (p: Provider, agent = false) => act(() => runTest(p, agent));
  const openAssistant = (p: Provider) => {
    localStorage.setItem("gulunote.provider", p.id);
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
    localStorage.setItem("gulunote.provider", p.id);
    setSelected(p.id);
    return p;
  };
  const p = items.find((item) => item.id === selected);
  const codex = !p || p.kind === "codex";
  const ready = providerReady(p);
  const actions = p && (
    <div className="action-row">
      {ready ? (
        <button
          className="primary"
          disabled={busy}
          onClick={() => openAssistant(p)}
        >
          开始提问
        </button>
      ) : (
        !!p.model &&
        (codex || p.key_configured) && (
          <button
            className="primary"
            disabled={busy || !local}
            onClick={() => void setup(p)}
          >
            验证并开始提问
          </button>
        )
      )}
      {p.kind === "mock" && (
        <button
          className="secondary"
          disabled={busy || !local}
          onClick={() => void test(p)}
        >
          测试连接
        </button>
      )}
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
          {p.kind !== "mock" && (
            <button role="menuitem" onClick={() => edit(p)}>
              编辑配置
            </button>
          )}
          {enabled && !!p.model && p.kind !== "mock" && (
            <>
              <button role="menuitem" onClick={() => void test(p)}>
                测试连接
              </button>
              {!!p.parameters_json.agent_mode && (
                <button
                  role="menuitem"
                  disabled={!p.verified}
                  onClick={() => void test(p, true)}
                >
                  测试知识库能力
                </button>
              )}
            </>
          )}
          {p.key_configured && (
            <button
              role="menuitem"
              className="danger"
              onClick={async () => {
                if (
                  await ask({
                    title: "清除密钥",
                    message:
                      "清除「" +
                      p.display_name +
                      "」的 API Key？之后需要重新填写。",
                    confirm: "清除密钥",
                    danger: true,
                  })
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
                await ask({
                  title: "删除服务配置",
                  message: "删除「" + p.display_name + "」？相关请求会停止。",
                  confirm: "删除配置",
                  danger: true,
                })
              )
                void act(async () => {
                  await write(`/providers/${p.id}/delete`, {
                    expected_revision: p.revision,
                  });
                  if (localStorage.getItem("gulunote.provider") === p.id)
                    localStorage.removeItem("gulunote.provider");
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
              {local && (
                <button
                  className="primary"
                  disabled={saving}
                  onClick={onEnable}
                >
                  开启 AI 调用
                </button>
              )}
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
                        <button
                          className="secondary"
                          disabled={busy}
                          onClick={() => edit(p)}
                        >
                          填写 API Key
                        </button>
                      ) : (
                        <APIModel
                          key={p.id + p.revision}
                          provider={p}
                          edit={() => edit(p)}
                          disabled={busy}
                          onSave={(m) => act(() => saveModel(p, m))}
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
                  <button
                    className="secondary"
                    onClick={() =>
                      void write(`/jobs/${job}/cancel`).catch((e) =>
                        setError(e.message),
                      )
                    }
                  >
                    停止测试
                  </button>
                  <button
                    className="text-button"
                    onClick={() => navigate("/activity")}
                  >
                    查看后台任务
                  </button>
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
                  setShowForm(true);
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
            onSubmit={(e) => {
              e.preventDefault();
              void act(async () => {
                const old = items.find((p) => p.id === form.id);
                const secret = form.key.trim();
                if (form.key && !/^[!-~]+$/.test(secret))
                  throw Error("请仅粘贴 API Key，不要包含空格、前缀或换行。");
                const p = await write(
                  old ? `/providers/${old.id}` : "/providers",
                  {
                    display_name: form.name.trim() || "API 服务",
                    kind: form.kind,
                    endpoint: form.kind === "codex" ? "" : form.endpoint.trim(),
                    model: form.model.trim(),
                    parameters: {
                      ...old?.parameters_json,
                      agent_mode: form.agent,
                    },
                    ...(old ? { expected_revision: old.revision } : {}),
                  },
                  old ? "PUT" : "POST",
                );
                setForm({ ...form, id: p.id });
                if (secret)
                  await write(`/providers/${p.id}/credentials`, {
                    expected_revision: p.revision,
                    action: "set",
                    secret,
                  });
                setShowForm(false);
                setForm(empty);
                localStorage.setItem("gulunote.provider", p.id);
                setSelected(p.id);
                setMessage("配置已保存");
              });
            }}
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
              <input
                type="checkbox"
                checked={form.agent}
                onChange={(e) => setForm({ ...form, agent: e.target.checked })}
              />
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
  const changed = value.trim() !== p.model;
  return (
    <>
      <div className="account-address">
        <span>{p.endpoint}</span>
        <button className="text-button" disabled={disabled} onClick={edit}>
          编辑配置
        </button>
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
              {models.map((m) => (
                <option key={m} value={m}>
                  {m}
                </option>
              ))}
            </select>
          ) : (
            <input
              aria-label={`模型 ${p.display_name}`}
              className="form-input"
              placeholder="输入模型名称"
              disabled={disabled || loading}
              value={value}
              onChange={(e) => setValue(e.target.value)}
            />
          )}
        </label>
        {models.length ? (
          <button
            className="text-button"
            disabled={disabled}
            onClick={() => setModels([])}
          >
            手动填写
          </button>
        ) : (
          <button
            className="secondary"
            disabled={disabled || loading}
            onClick={() => void load()}
          >
            {loading ? "正在读取…" : "读取模型列表"}
          </button>
        )}
        {changed && (
          <button
            className="primary"
            disabled={disabled || loading || !value.trim()}
            onClick={() => void onSave(value.trim())}
          >
            应用模型
          </button>
        )}
      </div>
      {!changed && children}
    </>
  );
}

export function RuntimeAccess() {
  const [status, setStatus] = useState<{
      state: string;
      urls?: string[];
      error?: string;
      network?: { state: string; message?: string };
    }>(),
    [local, setLocal] = useState(false),
    [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const load = async () => {
    const [s, b] = await Promise.all([api("/runtime/access"), connect()]);
    setStatus(s);
    setLocal(b.capabilities.management);
    setError("");
  };
  useEffect(() => {
    let active = true;
    const tick = () => {
      if (active) void load().catch((e) => setError(e.message));
    };
    tick();
    const t = setInterval(tick, 2000);
    return () => {
      active = false;
      clearInterval(t);
    };
  }, []);
  return (
    <>
      <p role="status">
        局域网访问：
        {{
          running: "已开启",
          starting: "正在准备连接",
          authorizing: "等待电脑上的系统授权",
          disabled: "已关闭",
          failed: "开启失败",
        }[status?.state || ""] || "正在检查"}
      </p>
      {status?.urls?.map((u) => (
        <p key={u}>
          <a href={u}>{u}</a>{" "}
          <button
            className="text-button"
            onClick={() => void copyText(u).catch((e) => setError(e.message))}
          >
            复制地址
          </button>
        </p>
      ))}
      <ErrorMessage
        message={
          error ||
          status?.error ||
          (status?.network?.state === "failed"
            ? status.network.message || "系统网络准备失败"
            : "")
        }
      />
      {status?.state === "running" &&
        status.network &&
        status.network.state !== "ready" &&
        status.network.state !== "failed" && (
          <p role="status">
            {status.network.message || "正在恢复系统网络连接，请稍候。"}
          </p>
        )}
      {status?.state === "authorizing" && (
        <p>请在部署电脑上确认系统授权；后续开启会复用有效的应用规则。</p>
      )}
      {status?.state === "running" && (
        <p>
          服务已启动。请使用另一台设备打开上方地址确认连接；网络隔离或组织策略仍可能限制访问。
        </p>
      )}
      <p>
        开启后，同一局域网的设备直接打开上方地址即可使用，无需证书。仅在可信网络中开启，网络内设备可读取和编辑笔记；账号配置与备份仍只能在本机操作。
      </p>
      {status && !status.urls?.length && (
        <p>暂未检测到可用的局域网地址，请连接 Wi-Fi 或有线网络后重试。</p>
      )}
      <button
        className="secondary"
        disabled={
          !local ||
          busy ||
          status?.state === "starting" ||
          status?.state === "authorizing"
        }
        onClick={() => {
          setBusy(true);
          setError("");
          void write("/runtime/lan", {
            action:
              status?.state === "running" || status?.state === "starting"
                ? "disable"
                : "enable",
          })
            .then(() => load())
            .catch((e) => setError(e.message))
            .finally(() => setBusy(false));
        }}
      >
        {status?.state === "running" || status?.state === "starting"
          ? "关闭局域网访问"
          : "启用局域网访问"}
      </button>
      {!local && <p>局域网开关只能通过本机入口操作。</p>}
    </>
  );
}

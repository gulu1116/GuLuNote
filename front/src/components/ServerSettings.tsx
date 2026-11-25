import { useEffect, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { api, connect, write } from "../data/server";
import { useLibrary } from "../data/context";
import { ErrorMessage, Modal } from "./Primitives";
import { CodexAccount } from "./CodexAccount";
import { aiErrorMessage } from "../lib/ai-errors";
import { copyText } from "../lib/clipboard";
import {
  type Provider,
  providerStatus,
  providerReady,
  aiPhase,
} from "../lib/providers";
import { useUnsavedChanges } from "../hooks/unsaved";
const empty = {
  id: "",
  name: "API 服务",
  endpoint: "",
  model: "",
  key: "",
  kind: "openai_compatible_chat_completions",
  agent: true,
};
export function ProviderSettings() {
  const [items, setItems] = useState<Provider[]>([]),
    [form, setForm] = useState(empty),
    [showForm, setShowForm] = useState(false),
    [local, setLocal] = useState(false),
    [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [message, setMessage] = useState(""),
    [job, setJob] = useState("");
  const [selected, setSelected] = useState("");
  const [adding, setAdding] = useState(false);
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const returnTo = params.get("returnTo");
  useUnsavedChanges(showForm && !!(form.endpoint || form.key || form.model));
  const load = async () => {
    const [r, b] = await Promise.all([
      api<{ items: Provider[] }>("/providers"),
      connect(),
    ]);
    setItems(r.items);
    setSelected((old) =>
      r.items.some((p) => p.id === old) ? old : r.items[0]?.id || "",
    );
    setLocal(b.capabilities.management);
  };
  useEffect(() => {
    void load().catch((e) => setError(e.message));
    if (params.get("add") === "api") setShowForm(true);
  }, []);
  const act = async (fn: () => Promise<void>) => {
    setBusy(true);
    setError("");
    try {
      await fn();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      await load().catch((e) => setError(e.message));
      window.dispatchEvent(new Event("gulunote:providers"));
      setBusy(false);
      setJob("");
    }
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
  return (
    <div className="provider-settings">
      {returnTo &&
        ["/notes/", "/assistant", "/organize", "/knowledge"].some((path) =>
          returnTo.startsWith(path),
        ) && (
          <button className="secondary" onClick={() => navigate(returnTo)}>
            {returnTo.startsWith("/notes/") ? "返回当前笔记" : "返回原来的操作"}
          </button>
        )}
      <ErrorMessage message={error} retry={() => void load()} />
      {!local && <p>请通过电脑本机入口配置 AI 服务。</p>}
      <div className="provider-heading">
        <div>
          <h3>我的服务</h3>
          <p className="inline-note">选择服务查看状态和模型，再开始提问。</p>
        </div>
        <button
          className="primary"
          disabled={busy || !local}
          onClick={() => setAdding(true)}
        >
          添加服务
        </button>
      </div>
      {adding && (
        <Modal
          title="添加 AI 服务"
          onClose={() => {
            if (!busy) setAdding(false);
          }}
        >
          <p>选择一种接入方式，每个账号或 API 服务单独保存。</p>
          <div className="action-row">
            <button
              className="primary"
              disabled={busy || !local}
              onClick={() => {
                const popup = window.open("about:blank", "_blank");
                if (popup) popup.opener = null;
                void act(async () => {
                  try {
                    const p = await write("/providers", {
                      display_name: `Codex 账号 ${items.filter((p) => p.kind === "codex").length + 1}`,
                      kind: "codex",
                      model: "",
                      endpoint: "",
                      parameters: { agent_mode: true },
                    });
                    localStorage.setItem("gulunote.provider", p.id);
                    setSelected(p.id);
                    setAdding(false);
                    const login = await write(
                      `/providers/${p.id}/codex/login`,
                      { expected_revision: p.revision, method: "browser" },
                      "POST",
                      AbortSignal.timeout(60000),
                    );
                    if (popup && login.authUrl)
                      popup.location.href = login.authUrl;
                    else popup?.close();
                    setMessage("请在官方页面完成登录，下方状态会自动更新。");
                  } catch (e) {
                    popup?.close();
                    throw e;
                  }
                });
              }}
            >
              登录 Codex 账号
            </button>
            <button
              className="secondary"
              disabled={busy || !local}
              onClick={() => {
                setForm(empty);
                setAdding(false);
                setShowForm(true);
              }}
            >
              添加 API 服务
            </button>
          </div>
        </Modal>
      )}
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
          <button className="text-button" onClick={() => navigate("/activity")}>
            查看后台任务
          </button>
        </div>
      )}
      {items.length === 0 && (
        <p className="empty-state">
          还没有 AI 服务，点击“添加服务”连接账号或 API。
        </p>
      )}
      <div className="provider-workspace">
        <nav className="provider-list" aria-label="AI 服务列表">
          {items.map((p) => (
            <button
              key={p.id}
              className={selected === p.id ? "selected" : ""}
              aria-current={selected === p.id ? "true" : undefined}
              disabled={busy}
              onClick={() => {
                setSelected(p.id);
                setError("");
                setMessage("");
              }}
            >
              <strong>{p.display_name}</strong>
              <small>
                {p.kind === "codex"
                  ? "Codex 账号"
                  : p.kind === "mock"
                    ? "模拟服务"
                    : "API 服务"}{" "}
                · {providerStatus(p)}
              </small>
            </button>
          ))}
        </nav>
        {items
          .filter((p) => p.id === selected)
          .map((p) => (
            <section className="provider-card file-row" key={p.id}>
              <h3>{p.display_name}</h3>
              <p>
                {p.model || "待选择模型"} · {providerStatus(p)}
              </p>
              <p className="inline-note">
                连接：{p.verified ? "测试通过" : "尚未通过"} · 知识库能力：
                {p.agent_verified ? "测试通过" : "尚未通过"} ·{" "}
                {p.parameters_json.agent_mode ? "分步检索" : "直接问答"}
              </p>
              <p className="ai-next-step">
                {providerReady(p)
                  ? p.kind === "mock"
                    ? "模拟服务可用，可演示问答流程"
                    : "可以开始提问"
                  : !p.model
                    ? "下一步：选择模型"
                    : p.kind !== "codex" && !p.key_configured
                      ? "下一步：编辑配置，填写 API Key"
                      : !p.verified
                        ? "下一步：先测试连接"
                        : p.parameters_json.agent_mode && !p.agent_verified
                          ? "下一步：测试知识库能力"
                          : "可以开始提问"}
              </p>
              {p.kind === "codex" ? (
                <CodexAccount
                  provider={p}
                  local={local}
                  disabled={busy}
                  onChange={load}
                  onModelSelect={(m) => saveModel(p, m)}
                />
              ) : p.kind === "mock" ? (
                <p className="inline-note">模拟配置，不调用外部模型。</p>
              ) : (
                <APIModel
                  provider={p}
                  disabled={busy || !local}
                  onSave={(m) => act(() => saveModel(p, m))}
                />
              )}
              {p.kind !== "codex" && p.kind !== "mock" && !p.key_configured && (
                <button
                  className="primary"
                  disabled={busy || !local}
                  onClick={() => edit(p)}
                >
                  填写 API Key
                </button>
              )}
              {!providerReady(p) &&
                p.model &&
                (p.kind === "codex" || p.key_configured) && (
                  <button
                    className="primary"
                    disabled={busy || !local}
                    onClick={() => void setup(p)}
                  >
                    检查并开始提问
                  </button>
                )}
              {providerReady(p) && (
                <button
                  className="primary"
                  disabled={busy}
                  onClick={() => openAssistant(p)}
                >
                  开始提问
                </button>
              )}
              <details className="provider-more">
                <summary>配置与诊断</summary>
                <div className="action-row">
                  <button
                    className="secondary"
                    disabled={busy || !local || (!p.model && p.kind !== "mock")}
                    onClick={() => void test(p)}
                  >
                    测试连接
                  </button>
                  {!!p.parameters_json.agent_mode && (
                    <button
                      className="secondary"
                      disabled={busy || !local || !p.model || !p.verified}
                      onClick={() => void test(p, true)}
                    >
                      测试知识库能力
                    </button>
                  )}
                  <button
                    className="text-button"
                    disabled={busy || !local || p.kind === "mock"}
                    onClick={() => edit(p)}
                  >
                    编辑配置
                  </button>
                  <button
                    className="text-button danger"
                    disabled={busy || !local}
                    onClick={() => {
                      if (confirm("删除此服务配置？相关请求会停止。"))
                        void act(async () => {
                          await write(`/providers/${p.id}/delete`, {
                            expected_revision: p.revision,
                          });
                          if (
                            localStorage.getItem("gulunote.provider") === p.id
                          )
                            localStorage.removeItem("gulunote.provider");
                        });
                    }}
                  >
                    删除配置
                  </button>
                </div>
                {p.key_configured && (
                  <button
                    className="text-button danger"
                    disabled={busy || !local}
                    onClick={() => {
                      if (
                        confirm(
                          "清除本配置的 API Key？之后需要重新填写才能使用。",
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
              </details>
            </section>
          ))}
      </div>
      {showForm && (
        <Modal
          title={form.id ? "编辑服务配置" : "添加 API 服务"}
          onClose={() => {
            if (
              !busy &&
              (!(form.endpoint || form.key || form.model) ||
                confirm("放弃尚未保存的配置？"))
            ) {
              setShowForm(false);
              setForm(empty);
            }
          }}
        >
          <ErrorMessage message={error} />
          <form
            className="provider-form"
            onSubmit={(e) => {
              e.preventDefault();
              void act(async () => {
                const old = items.find((p) => p.id === form.id);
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
                if (form.key)
                  await write(`/providers/${p.id}/credentials`, {
                    expected_revision: p.revision,
                    action: "set",
                    secret: form.key,
                  });
                setShowForm(false);
                setForm(empty);
                localStorage.setItem("gulunote.provider", p.id);
                setSelected(p.id);
                setMessage("配置已保存，请在对应配置中选择模型并测试。");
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
                  使用兼容 Chat Completions 的接口。填写基础地址即可，粘贴完整的
                  /chat/completions 地址也会自动整理。
                </p>
                <label>
                  API Key
                  <input
                    className="form-input"
                    aria-label="API Key"
                    type="password"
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
              模型（可先留空，再从列表选择）
              <input
                className="form-input"
                aria-label="模型"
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
              允许 Agent 在每次提问时搜索并读取所选范围内的笔记
              <small>只提供资料和引用，不会自动改目录、标签或正文。</small>
            </label>
            <div className="action-row">
              <button className="primary" disabled={busy || !local}>
                {busy ? "正在保存" : "保存服务配置"}
              </button>
              <button
                type="button"
                className="secondary"
                disabled={busy}
                onClick={() => {
                  if (
                    !(form.endpoint || form.key || form.model) ||
                    confirm("放弃尚未保存的配置？")
                  ) {
                    setShowForm(false);
                    setForm(empty);
                  }
                }}
              >
                取消编辑
              </button>
            </div>
          </form>
        </Modal>
      )}
      <p className="inline-note">
        测试只发送固定文字或合成资料；不会发送你的笔记。实际问答和分析由你主动发起。模型列表不代表已获得调用权限，需要通过测试确认。
      </p>
    </div>
  );
}
function APIModel({
  provider: p,
  disabled,
  onSave,
}: {
  provider: Provider;
  disabled: boolean;
  onSave: (model: string) => Promise<void>;
}) {
  const [models, setModels] = useState<string[]>([]),
    [value, setValue] = useState(p.model),
    [error, setError] = useState("");
  useEffect(() => setValue(p.model), [p.model, p.revision]);
  return (
    <div>
      <ErrorMessage message={error} />
      <div className="action-row">
        <label>
          模型
          <input
            aria-label={`模型 ${p.display_name}`}
            className="form-input"
            list={`models-${p.id}`}
            value={value}
            onChange={(e) => setValue(e.target.value)}
          />
          <datalist id={`models-${p.id}`}>
            {models.map((m) => (
              <option key={m} value={m} />
            ))}
          </datalist>
        </label>
        <button
          className="secondary"
          disabled={disabled || !p.key_configured}
          onClick={() =>
            void api(`/providers/${p.id}/models`)
              .then((r) => {
                setModels(r.items.map((m: any) => m.model));
                setError("");
              })
              .catch((e) => setError(e.message))
          }
        >
          读取模型列表
        </button>
        <button
          className="secondary"
          disabled={disabled || !value.trim() || value === p.model}
          onClick={() => void onSave(value.trim())}
        >
          应用模型
        </button>
      </div>
      {models.length > 0 && (
        <label>
          从列表选择
          <select
            className="form-input"
            aria-label={`选择模型 ${p.display_name}`}
            value={value}
            onChange={(e) => {
              setValue(e.target.value);
              void onSave(e.target.value);
            }}
          >
            <option value="">选择模型</option>
            {models.map((m) => (
              <option value={m} key={m}>
                {m}
              </option>
            ))}
          </select>
        </label>
      )}
    </div>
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

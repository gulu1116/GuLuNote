import { copyText } from "../lib/clipboard";
import { useEffect, useState } from "react";
import { api, write, confirmCodexLogin } from "../data/server";
import { ErrorMessage } from "./Primitives";

type Status = {
  authenticated: boolean;
  account: { email?: string } | null;
  login: {
    state: string;
    type?: string;
    authUrl?: string;
    userCode?: string;
  } | null;
};
export function CodexAccount({
  provider,
  local,
  disabled = false,
  onChange,
  onModelSelect,
}: {
  provider: { id: string; revision: string; model?: string };
  local: boolean;
  disabled?: boolean;
  onChange: () => Promise<void>;
  onModelSelect?: (model: string) => Promise<void>;
}) {
  const [status, setStatus] = useState<Status>(),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [models, setModels] = useState<string[]>([]),
    [modelsLoaded, setModelsLoaded] = useState(false),
    [refresh, setRefresh] = useState(0);
  const loadModels = async () => {
    const r = await api<{ items: { model: string; isDefault?: boolean }[] }>(
      `/providers/${provider.id}/codex/models`,
    );
    setModels(r.items.map((m) => m.model));
    setModelsLoaded(true);
    if (!provider.model && r.items.length && onModelSelect)
      await onModelSelect(
        (r.items.find((m) => m.isDefault) || r.items[0]).model,
      );
  };
  useEffect(() => {
    if (!local || !refresh) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      try {
        const next = await api<Status>(
          `/providers/${provider.id}/codex/status`,
        );
        if (!active) return;
        setStatus(next);
        setError("");
        if (next.login?.state === "pending") timer = setTimeout(tick, 1500);
      } catch (e) {
        if (active) setError((e as Error).message);
      }
    };
    void tick();
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [provider.id, provider.revision, local, refresh]);
  useEffect(() => {
    setModels([]);
    setModelsLoaded(false);
  }, [provider.id, provider.revision, status?.authenticated]);
  const control = async (action: string, method?: "browser" | "device") => {
    const login =
      action === "login" && method ? confirmCodexLogin(method) : null;
    if (action === "login" && !login) return;
    const popup =
      action === "login" && method === "browser"
        ? window.open("about:blank", "_blank")
        : null;
    if (popup) popup.opener = null;
    setBusy(true);
    setError("");
    try {
      const r = login
        ? await login(provider)
        : await write(
            `/providers/${provider.id}/codex/${action}`,
            { expected_revision: provider.revision },
            "POST",
            AbortSignal.timeout(60000),
          );
      if (popup && r.authUrl) popup.location.href = r.authUrl;
      else if (popup) popup.close();
    } catch (e) {
      popup?.close();
      setError((e as Error).message);
    } finally {
      await onChange().catch((e) => setError(e.message));
      setRefresh((v) => v + 1);
      setBusy(false);
    }
  };
  return (
    <div className="codex-account">
      <p>
        {status?.authenticated ? (
          `已登录 ${status.account?.email || "官方账号"}`
        ) : status ? (
          "尚未登录"
        ) : local ? (
          <button
            className="secondary"
            onClick={() => setRefresh((v) => v + 1)}
          >
            查看账号状态
          </button>
        ) : (
          "请在本机查看账号登录状态"
        )}
      </p>
      <ErrorMessage message={error} retry={() => setRefresh((v) => v + 1)} />
      {status?.login?.state === "pending" && (
        <div role="status">
          {status.login.authUrl ? (
            <p>
              在官方页面完成登录后，此处会自动更新。
              <a
                href={status.login.authUrl}
                target="_blank"
                rel="noopener noreferrer"
              >
                重新打开官方登录页
              </a>
            </p>
          ) : (
            <p>
              打开{" "}
              <a
                href="https://auth.openai.com/codex/device"
                target="_blank"
                rel="noopener noreferrer"
              >
                官方设备授权页
              </a>
              ，输入设备码 <strong>{status.login.userCode}</strong>{" "}
              <button
                className="secondary"
                onClick={() =>
                  copyText(status.login!.userCode || "").catch(() =>
                    setError("复制失败，请手动复制设备码"),
                  )
                }
              >
                复制设备码
              </button>
              。若页面提示未启用设备授权，请在账号安全设置中启用。
            </p>
          )}
          <button
            className="secondary"
            disabled={busy || disabled}
            onClick={() => void control("cancel-login")}
          >
            取消登录
          </button>
        </div>
      )}
      {status?.login?.state === "failed" && (
        <p role="alert">登录未完成或已过期，请重新登录。</p>
      )}
      {!status?.authenticated && status?.login?.state !== "pending" && (
        <div className="action-row">
          <button
            className="primary"
            disabled={!local || busy || disabled}
            onClick={() => void control("login", "browser")}
          >
            {busy ? "正在打开登录…" : "登录官方账号"}
          </button>
          <button
            className="secondary"
            disabled={!local || busy || disabled}
            onClick={() => void control("login", "device")}
          >
            使用设备码登录
          </button>
        </div>
      )}
      {status?.authenticated && (
        <>
          <label>
            账号模型
            <select
              className="form-input"
              aria-label="账号模型"
              disabled={busy || disabled}
              value={provider.model || ""}
              onChange={(e) => {
                setBusy(true);
                onModelSelect?.(e.target.value)
                  .catch((err) => setError(err.message))
                  .finally(() => setBusy(false));
              }}
            >
              <option value="">选择模型</option>
              {models.map((m) => (
                <option value={m} key={m}>
                  {m}
                </option>
              ))}
              {provider.model && !models.includes(provider.model) && (
                <option value={provider.model}>{provider.model}</option>
              )}
            </select>
          </label>
          {modelsLoaded &&
            provider.model &&
            !models.includes(provider.model) && (
              <p className="inline-note" role="status">
                当前配置的模型未出现在账号模型列表中。请选择列表中的可用模型，再测试连接和知识库能力。
              </p>
            )}
          <details className="account-more">
            <summary>账号操作</summary>{" "}
            <div className="action-row">
              <button
                className="secondary"
                disabled={busy || disabled}
                onClick={() =>
                  void loadModels().catch((e) => setError(e.message))
                }
              >
                刷新模型列表
              </button>
              <button
                className="text-button danger"
                disabled={busy || disabled}
                onClick={() => {
                  if (confirm("退出 GuLuNote 中的官方账号？"))
                    void control("logout");
                }}
              >
                退出账号
              </button>
            </div>
          </details>
        </>
      )}
      <p className="inline-note">
        由官方页面处理账号密码和验证码。登录后选择模型，再测试连接与知识库能力。
      </p>
    </div>
  );
}

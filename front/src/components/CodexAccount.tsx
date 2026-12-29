import { ask } from "../lib/confirm";
import { useEffect, useState } from "react";
import { copyText } from "../lib/clipboard";
import { api, write } from "../data/session";
import { confirmCodexLogin } from "../data/server";
import { ErrorMessage } from "./Primitives";
import type { Provider } from "../lib/providers";

type Status = {
  authenticated: boolean;
  account: { email?: string } | null;
  login: {
    state: string;
    authUrl?: string;
    verificationUrl?: string;
    userCode?: string;
  } | null;
};

export function CodexAccount({
  provider,
  disabled,
  act,
  create,
  onModelSelect,
  children,
}: {
  provider?: Provider;
  disabled: boolean;
  act: (fn: () => Promise<void>) => Promise<void>;
  create: () => Promise<{ id: string; revision: string }>;
  onModelSelect: (p: Provider, model: string) => Promise<void>;
  children?: React.ReactNode;
}) {
  const [status, setStatus] = useState<Status>();
  const [error, setError] = useState("");
  const [models, setModels] = useState<string[]>([]);
  const [refresh, setRefresh] = useState(0);
  const [loadingModels, setLoadingModels] = useState(false);
  const id = provider?.id;
  const base = `/providers/${id}/codex`;
  const pending = status?.login?.state === "pending" ? status.login : null;

  useEffect(() => {
    if (!id) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      try {
        const next = await api<Status>(base + "/status");
        if (!active) return;
        setStatus(next);
        setError("");
        if (next.login?.state === "pending") timer = setTimeout(tick, 1600);
      } catch (e) {
        if (active) setError((e as Error).message);
      }
    };
    void tick();
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [base, id, provider?.revision, refresh]);

  const authenticated = !!status?.authenticated;
  useEffect(() => {
    if (!authenticated || !provider) return;
    let active = true;
    setLoadingModels(true);
    api<{ items: { model: string; isDefault?: boolean }[] }>(base + "/models")
      .then(async ({ items }) => {
        if (!active) return;
        setModels(items.map((m) => m.model));
        if (!items.length) throw Error("此账号暂无可用模型，请检查账号权限。");
        if (!provider.model) {
          const model = (items.find((m) => m.isDefault) || items[0]).model;
          await onModelSelect(provider, model);
        }
      })
      .catch((e) => {
        if (active) setError(e.message);
      })
      .finally(() => {
        if (active) setLoadingModels(false);
      });
    return () => {
      active = false;
    };
  }, [authenticated, base, refresh]);

  const login = async (method: "browser" | "device") => {
    const start = await confirmCodexLogin(method);
    if (!start) return;
    const popup =
      method === "browser" ? window.open("about:blank", "_blank") : null;
    if (popup) popup.opener = null;
    setError("");
    void act(async () => {
      try {
        const result = await start(provider || (await create()));
        if (popup && result.authUrl) popup.location.href = result.authUrl;
        else popup?.close();
        setStatus({ authenticated: false, account: null, login: result });
      } catch (e) {
        popup?.close();
        throw e;
      }
    });
  };
  const control = async (action: "cancel-login" | "logout") => {
    if (
      !provider ||
      (action === "logout" &&
        !(await ask({
          title: "退出 Codex",
          message: "退出此账号？仅影响 GuLuNote。",
          confirm: "退出账号",
          danger: true,
        })))
    )
      return;
    void act(async () => {
      await write(
        base + "/" + action,
        { expected_revision: provider.revision },
        "POST",
        AbortSignal.timeout(60000),
      );
      setStatus(undefined);
      setModels([]);
    });
  };
  const retry = () => setRefresh((v) => v + 1);
  return (
    <div className="codex-account">
      <ErrorMessage message={error} retry={retry} />
      {pending ? (
        <div className="login-wait" role="status">
          <p>等待官方授权，完成后这里会自动更新。</p>
          <div className="action-row">
            {pending.authUrl ? (
              <a
                className="secondary"
                href={pending.authUrl}
                target="_blank"
                rel="noopener noreferrer"
              >
                打开登录页
              </a>
            ) : (
              <>
                <a
                  className="secondary"
                  href={pending.verificationUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                >
                  打开设备授权页
                </a>
                <strong>{pending.userCode}</strong>
                <button
                  className="text-button"
                  onClick={() =>
                    copyText(pending.userCode || "").catch(() =>
                      setError("请手动复制设备码"),
                    )
                  }
                >
                  复制设备码
                </button>
              </>
            )}
            <button
              className="text-button"
              disabled={disabled}
              onClick={() => control("cancel-login")}
            >
              取消登录
            </button>
          </div>
        </div>
      ) : authenticated ? (
        <>
          <div className="account-address">
            <span>已登录 · {status?.account?.email || "ChatGPT 账号"}</span>
            <button
              className="text-button"
              disabled={disabled}
              onClick={() => control("logout")}
            >
              退出账号
            </button>
          </div>
          <div className="action-row">
            <label>
              模型
              <select
                className="form-input"
                aria-label="账号模型"
                disabled={disabled || loadingModels}
                value={provider?.model || ""}
                onChange={(e) => {
                  const model = e.target.value;
                  if (provider && model)
                    void act(() => onModelSelect(provider, model));
                }}
              >
                <option value="" disabled>
                  {loadingModels ? "正在读取模型…" : "选择模型"}
                </option>
                {models.map((m) => (
                  <option key={m} value={m}>
                    {m}
                  </option>
                ))}
                {provider?.model && !models.includes(provider.model) && (
                  <option value={provider.model}>{provider.model}</option>
                )}
              </select>
            </label>
            <button
              className="text-button"
              disabled={loadingModels || disabled}
              onClick={retry}
            >
              刷新模型
            </button>
          </div>
          {provider?.model &&
            models.length > 0 &&
            !models.includes(provider.model) && (
              <p role="status">当前模型已不在列表中，请重新选择。</p>
            )}
          {children}
        </>
      ) : id && !status && !error ? (
        <p role="status">正在检查登录状态…</p>
      ) : (
        <>
          {status?.login?.state === "failed" && (
            <p role="alert">登录未完成或已过期，请重试。</p>
          )}
          <p>用 ChatGPT 账号在官方页面授权，无需 API Key。</p>
          <div className="action-row">
            <button
              className="primary"
              disabled={disabled}
              onClick={() => login("browser")}
            >
              登录 Codex
            </button>
            <button
              className="secondary"
              disabled={disabled}
              onClick={() => login("device")}
            >
              使用设备码
            </button>
          </div>
        </>
      )}
    </div>
  );
}

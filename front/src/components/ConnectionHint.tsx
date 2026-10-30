import { useEffect, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { api } from "../data/server";
import { type Provider, providerReady, providerStatus } from "../lib/providers";

type Connection = { known: boolean; connected: boolean };
export function ConnectionHint({
  provider,
  agent = false,
}: {
  provider?: Provider;
  agent?: boolean;
}) {
  const [state, setState] = useState<Connection>();
  const [error, setError] = useState("");
  const navigate = useNavigate(),
    location = useLocation();
  useEffect(() => {
    let active = true;
    const load = () =>
      api<Connection>("/ai/connections")
        .then((r) => {
          if (active) {
            setState(r);
            setError("");
          }
        })
        .catch(() => {
          if (active) setError("接入状态暂时无法读取");
        });
    void load();
    window.addEventListener("gulunote:providers", load);
    window.addEventListener("focus", load);
    return () => {
      active = false;
      window.removeEventListener("gulunote:providers", load);
      window.removeEventListener("focus", load);
    };
  }, []);
  const settings = (api = false) =>
    navigate(
      `/settings/ai?${api ? "add=api&" : ""}returnTo=${encodeURIComponent(location.pathname + location.search)}`,
    );
  if (state?.known && !state.connected && !error)
    return (
      <div className="ai-setup">
        <h2>连接 AI</h2>
        <p>登录 Codex 账号或添加 API 服务，即可使用笔记助手。</p>
        <button className="primary" onClick={() => settings()}>
          登录 Codex 账号
        </button>{" "}
        <button className="secondary" onClick={() => settings(true)}>
          添加 API 服务
        </button>
      </div>
    );
  if (providerReady(provider, agent)) return null;
  return (
    <p className="ai-input-hint" role="status">
      {error ||
        (!state
          ? "正在检查接入状态…"
          : provider
            ? providerStatus(provider, agent)
            : "选择已有 AI 服务")}
      <button className="text-button" type="button" onClick={() => settings()}>
        检查当前服务
      </button>
    </p>
  );
}

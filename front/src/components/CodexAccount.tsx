import { useEffect, useState } from "react";
import { api, write } from "../data/server";
import { ErrorMessage } from "./Primitives";

type Status = {
  authenticated: boolean;
  account: { email?: string; planType?: string } | null;
  login: { state: string; userCode?: string; verificationUrl?: string } | null;
};
export function CodexAccount({
  provider,
  local,
  onChange,
}: {
  provider: { id: string; revision: string };
  local: boolean;
  onChange: () => Promise<void>;
}) {
  const [status, setStatus] = useState<Status>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [models, setModels] = useState<string[]>([]);
  const [refresh, setRefresh] = useState(0);
  useEffect(() => {
    if (!local) return;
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
        if (next.login?.state === "pending") timer = setTimeout(tick, 2500);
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

  const control = async (action: string) => {
    setBusy(true);
    setError("");
    try {
      await write(
        `/providers/${provider.id}/codex/${action}`,
        {
          expected_revision: provider.revision,
        },
        "POST",
        AbortSignal.timeout(60000),
      );
    } catch (e) {
      setError((e as Error).message);
    } finally {
      await onChange().catch((e) => setError(e.message));
      setBusy(false);
    }
  };
  return (
    <div>
      <p>
        {status?.authenticated
          ? `已授权 ${status.account?.email || "Codex 账号"}`
          : "未完成 Codex 授权"}
      </p>
      <ErrorMessage
        message={error}
        retry={() => setRefresh((value) => value + 1)}
      />
      {status?.login?.state === "pending" && (
        <p role="status">
          打开{" "}
          <a
            href="https://auth.openai.com/codex/device"
            target="_blank"
            rel="noopener noreferrer"
          >
            官方授权页面
          </a>
          ，输入设备码：<strong>{status.login.userCode}</strong>。
          完成后此页自动更新。若官方提示未启用设备授权，请先在账号安全设置中启用。
        </p>
      )}
      {status?.login?.state === "failed" && (
        <p>本次授权未完成或已过期，请重新授权。</p>
      )}
      <button
        disabled={
          !local ||
          busy ||
          status?.login?.state === "pending" ||
          status?.authenticated
        }
        onClick={() => void control("login")}
      >
        使用官方账号授权
      </button>
      {status?.login?.state === "pending" && (
        <button
          disabled={!local || busy}
          onClick={() => void control("cancel-login")}
        >
          取消授权
        </button>
      )}
      <button
        disabled={!local || busy || !status?.authenticated}
        onClick={() => void control("logout")}
      >
        退出本应用的 Codex 账号
      </button>
      <button
        disabled={!local || busy || !status?.authenticated}
        onClick={async () => {
          setBusy(true);
          setError("");
          try {
            const r = await api<{ items: { model: string }[] }>(
              `/providers/${provider.id}/codex/models`,
            );
            setModels(r.items.map((m) => m.model));
          } catch (e) {
            setError((e as Error).message);
          } finally {
            setBusy(false);
          }
        }}
      >
        查看可用模型
      </button>
      {models.length > 0 && (
        <p>
          可用模型：{models.join("、")}。在“编辑”中填写所选模型，再测试连接。
        </p>
      )}
      <small>
        授权状态和模型调用是否成功是两项检查；授权后请单独测试连接。
      </small>
    </div>
  );
}

import { memo, useEffect, useState } from "react";
import { QRCodeSVG } from "qrcode.react";
import { api, capabilities, write } from "../data/session";
import { copyText } from "../lib/clipboard";
import { ErrorMessage } from "./Primitives";

const states = {
  running: "已开启",
  starting: "正在准备连接",
  waiting: "等待网络恢复",
  authorizing: "请在电脑上确认系统授权",
  disabled: "已关闭",
  failed: "开启失败",
};
const links = { wifi: "Wi-Fi", ethernet: "有线网络", lan: "局域网" };
type LinkKind = keyof typeof links;
type Access = {
  state: keyof typeof states;
  urls: string[];
  links?: Record<string, LinkKind>;
  unavailable?: string[];
  error?: string;
  network?: { state: string; message?: string };
};

const Address = memo(function Address({
  url,
  kind,
}: {
  url: string;
  kind: LinkKind;
}) {
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    if (!copied) return;
    const timer = setTimeout(() => setCopied(false), 1800);
    return () => clearTimeout(timer);
  }, [copied]);
  return (
    <article className="lan-address">
      <QRCodeSVG
        value={url}
        marginSize={4}
        size={132}
        level="M"
        title={links[kind] + "访问二维码"}
      />
      <div>
        <strong>
          {links[kind]}
          {url === location.origin && " · 当前连接"}
        </strong>
        <a className="lan-url" href={url}>
          {url}
        </a>
        <button
          className="text-button"
          onClick={async () => {
            setError("");
            try {
              await copyText(url);
              setCopied(true);
            } catch (e) {
              setError((e as Error).message);
            }
          }}
        >
          {copied ? "已复制" : "复制地址"}
        </button>
        <ErrorMessage message={error} />
      </div>
    </article>
  );
});

export function RuntimeAccess() {
  const local = capabilities()?.management === true;
  const [status, setStatus] = useState<Access>();
  const [error, setError] = useState("");
  const [connectionError, setConnectionError] = useState("");
  const [pending, setPending] = useState<"enable" | "disable">();
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (busy) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    const start = Date.now();
    async function poll() {
      let delay = 2500;
      try {
        const next = await api<Access>("/runtime/access");
        if (!active) return;
        setStatus(next);
        setConnectionError("");
        const changing =
          next.state === "starting" || next.state === "authorizing";
        const awaitingChange =
          pending === "disable"
            ? next.state !== "disabled"
            : pending === "enable" && next.state === "disabled";
        if (awaitingChange) {
          if (Date.now() - start < 5000) delay = 350;
          else {
            setPending(undefined);
            setError("未收到开关状态更新，请重新检查连接。");
          }
        } else {
          if (pending) setPending(undefined);
          if (changing) delay = 700;
        }
      } catch (e) {
        if (!active) return;
        setStatus(undefined);
        setPending(undefined);
        setConnectionError((e as Error).message);
      }
      timer = setTimeout(poll, delay);
    }
    void poll();
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [pending, busy]);

  const enabled = status?.state === "running" || status?.state === "waiting";
  const opening =
    status?.state === "starting" || status?.state === "authorizing";
  const network = status?.network;
  const ready =
    status?.state === "running" && (!network || network.state === "ready");
  async function toggle() {
    setBusy(true);
    setError("");
    const action = enabled ? "disable" : "enable";
    try {
      await write("/runtime/lan", { action });
      setPending(action);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="lan-access" aria-label="局域网访问">
      <div className="lan-controls">
        <h3 role="status">
          局域网访问 ·{" "}
          {pending === "disable"
            ? "正在关闭"
            : pending
              ? "正在开启"
              : status
                ? states[status.state]
                : "正在检查"}
        </h3>
        <button
          className={enabled ? "secondary" : "primary"}
          disabled={!status || !local || opening || busy || !!pending}
          onClick={toggle}
        >
          {enabled || opening ? "关闭局域网访问" : "启用局域网访问"}
        </button>
      </div>
      <ErrorMessage message={connectionError || error || status?.error || ""} />
      {enabled && network && network.state !== "ready" && (
        <p role="status">
          {network.message || "正在恢复系统网络连接，请稍候。"}
        </p>
      )}
      {ready && !pending && status.urls.length > 0 && (
        <>
          <p>
            用同一局域网内的手机或平板扫码，也可以在浏览器输入完整地址。网线直连时，请选有线网络。
          </p>
          <div className="lan-addresses">
            {status.urls.map((url) => (
              <Address
                key={url}
                url={url}
                kind={status.links?.[new URL(url).hostname] ?? "lan"}
              />
            ))}
          </div>
          {status.unavailable?.length ? (
            <p role="status">
              部分地址未能启动，请检查端口是否被占用。上方地址仍可使用。
            </p>
          ) : null}
          <details>
            <summary>其他设备打不开？</summary>
            <p>
              核对当前地址和端口，保留
              http://。若一直超时，请检查设备间能否互访，以及网络隔离、代理或防火墙是否限制了该连接。
            </p>
          </details>
        </>
      )}
      {status && !status.urls.length && (
        <p>
          {enabled
            ? "正在等待可用的局域网地址。"
            : "请连接 Wi-Fi 或有线网络后重试。"}
        </p>
      )}
      <p className="lan-hint">
        {local
          ? "请只在可信网络中开启。开启后，网络内的设备可直接读写笔记。切换到不可信网络前请关闭，应用重启后默认关闭。"
          : "局域网开关、账号配置和备份由部署电脑管理。"}
      </p>
    </section>
  );
}

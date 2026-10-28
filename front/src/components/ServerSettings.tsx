import { useEffect, useState } from "react";
import { api, connect, write } from "../data/server";
import { useLibrary } from "../data/context";
import { ErrorMessage } from "./Primitives";
import { CodexAccount } from "./CodexAccount";
import { aiErrorMessage } from "../lib/ai-errors";

type Provider = {
  id: string;
  revision: string;
  display_name: string;
  kind: string;
  endpoint: string;
  model: string;
  key_configured: boolean;
  verified: boolean;
  parameters_json: Record<string, unknown>;
};
const empty = {
  id: "",
  name: "",
  endpoint: "",
  model: "",
  key: "",
  kind: "openai_compatible_chat_completions",
  agent: true,
};
export function ProviderSettings() {
  const [items, setItems] = useState<Provider[]>([]),
    [form, setForm] = useState(empty);
  const [error, setError] = useState(""),
    [message, setMessage] = useState(""),
    [busy, setBusy] = useState(false),
    [local, setLocal] = useState(false);
  const load = async () => {
    const [r, b] = await Promise.all([
      api<{ items: Provider[] }>("/providers"),
      connect(),
    ]);
    setItems(r.items);
    setLocal(b.capabilities.management);
  };
  useEffect(() => {
    void load().catch((e) => setError(e.message));
  }, []);
  const act = async (fn: () => Promise<void>) => {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      await fn();
      await load();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <>
      <ErrorMessage message={error} retry={() => void act(load)} />
      {!local && <p>请通过电脑本机入口管理服务商和密钥。</p>}
      {message && <p role="status">{message}</p>}
      {items.map((p) => (
        <div className="file-row" key={p.id}>
          <strong>
            {p.display_name} · {p.model || p.kind}
          </strong>
          <small>
            {p.kind === "codex"
              ? "Codex 官方账号"
              : p.key_configured
                ? "已配置密钥"
                : "未配置密钥"}{" "}
            · {p.parameters_json.agent_mode ? "知识库 Agent" : "直接问答"}
          </small>
          <small>
            {p.verified ? "当前配置连接测试通过" : "当前配置尚未通过连接测试"}
          </small>
          <button
            disabled={busy || !local || p.kind === "mock"}
            onClick={() =>
              setForm({
                id: p.id,
                name: p.display_name,
                endpoint: p.endpoint,
                model: p.model,
                key: "",
                kind: p.kind,
                agent: Boolean(p.parameters_json.agent_mode),
              })
            }
          >
            编辑
          </button>
          <button
            disabled={busy || !local || (p.kind !== "mock" && !p.model)}
            onClick={() =>
              void act(async () => {
                const r = await write(`/providers/${p.id}/test`, {
                  expected_revision: p.revision,
                });
                const deadline = Date.now() + 300000;
                while (Date.now() < deadline) {
                  const j = await api(`/jobs/${r.job_id}`);
                  if (j.state === "succeeded") {
                    setMessage("连接测试成功（仅发送测试文字）");
                    return;
                  }
                  if (
                    ["failed", "cancelled", "needs_confirmation"].includes(
                      j.state,
                    )
                  )
                    throw Error(aiErrorMessage(j.last_error || "测试未成功"));
                  await new Promise((r) => setTimeout(r, 700));
                }
                throw Error("连接测试仍在后台运行，请在后台任务查看");
              })
            }
          >
            测试连接
          </button>
          {p.key_configured && (
            <button
              disabled={busy || !local}
              onClick={() =>
                void act(async () => {
                  await write(`/providers/${p.id}/credentials`, {
                    expected_revision: p.revision,
                    action: "clear",
                  });
                  setMessage("密钥配置已清除");
                })
              }
            >
              清除密钥
            </button>
          )}
          <button
            disabled={busy || !local}
            onClick={() => {
              if (confirm("删除此服务商配置？正在处理的相关请求将取消。"))
                void act(async () => {
                  await write(`/providers/${p.id}/delete`, {
                    expected_revision: p.revision,
                  });
                  if (localStorage.getItem("gulunote.provider") === p.id)
                    localStorage.removeItem("gulunote.provider");
                  if (form.id === p.id) setForm(empty);
                  if (p.kind === "codex")
                    setMessage("配置已删除，官方授权清理由后台任务处理。");
                });
            }}
          >
            删除配置
          </button>
          {p.kind === "codex" && (
            <CodexAccount provider={p} local={local} onChange={load} />
          )}
        </div>
      ))}
      <h3>{form.id ? "编辑配置" : "添加 AI 服务"}</h3>
      <label>
        接入方式
        <select
          className="form-input"
          value={form.kind}
          disabled={Boolean(form.id)}
          onChange={(e) => setForm({ ...empty, kind: e.target.value })}
        >
          <option value="openai_compatible_chat_completions">
            兼容 Chat Completions 的 API
          </option>
          <option value="codex">Codex 官方账号</option>
        </select>
      </label>
      {(
        [
          ["name", "服务名称"],
          ["endpoint", "HTTPS API 地址"],
          ["model", "模型"],
          ["key", "API Key（地址不变时留空保留，切换地址需重新填写）"],
        ] as const
      )
        .filter(
          ([key]) =>
            form.kind !== "codex" || !["endpoint", "key"].includes(key),
        )
        .map(([key, label]) => (
          <label key={key}>
            {label}
            <input
              className="form-input"
              type={key === "key" ? "password" : "text"}
              autoComplete="off"
              value={form[key]}
              onChange={(e) => setForm({ ...form, [key]: e.target.value })}
            />
          </label>
        ))}
      <label className="checkline">
        <input
          type="checkbox"
          checked={form.agent}
          onChange={(e) => setForm({ ...form, agent: e.target.checked })}
        />
        知识库 Agent：允许在所选笔记范围内分步搜索和查阅；目录、标签仍需确认
      </label>
      {form.kind === "codex" && (
        <p>可先留空模型、保存并授权，再查看账号可用模型并编辑配置。</p>
      )}
      <button
        className="primary"
        disabled={
          busy ||
          !local ||
          !form.name.trim() ||
          (form.kind !== "codex" && (!form.endpoint || !form.model))
        }
        onClick={() =>
          void act(async () => {
            const old = items.find((p) => p.id === form.id);
            const p = await write(
              old ? `/providers/${old.id}` : "/providers",
              {
                display_name: form.name,
                endpoint: form.kind === "codex" ? "" : form.endpoint,
                model: form.model,
                kind: form.kind,
                parameters: { ...old?.parameters_json, agent_mode: form.agent },
                ...(old ? { expected_revision: old.revision } : {}),
              },
              old ? "PUT" : "POST",
            );
            setForm({ ...form, id: p.id, key: "" });
            if (form.key)
              await write(`/providers/${p.id}/credentials`, {
                expected_revision: p.revision,
                action: "set",
                secret: form.key,
              });
            setForm(empty);
            setMessage("配置已保存，请单独执行连接测试");
          })
        }
      >
        {busy ? "正在处理" : "保存服务配置"}
      </button>
      {form.id && (
        <button disabled={busy} onClick={() => setForm(empty)}>
          取消编辑
        </button>
      )}
      <p>
        仅在主动发送或测试时调用模型。Codex
        授权由官方页面完成，不需要在这里输入账号密码。
      </p>
    </>
  );
}

export function RuntimeAccess() {
  const [status, setStatus] = useState<{
      state: string;
      urls?: string[];
      error?: string;
    }>(),
    [local, setLocal] = useState(false),
    [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const load = async () => {
    const [s, b] = await Promise.all([api("/runtime/access"), connect()]);
    setStatus(s);
    setLocal(b.capabilities.management);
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
      <p>局域网监听：{status?.state || "正在检查"}</p>
      {status?.urls?.map((u) => (
        <p key={u}>
          <a href={u}>{u}</a>
        </p>
      ))}
      <ErrorMessage message={error || status?.error || ""} />
      <p>启用前需配置证书、允许的地址和来源；手机须信任该证书。</p>
      <button
        className="secondary"
        disabled={!local || busy}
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

export function ArchiveImport() {
  const { data, reload, notify } = useLibrary();
  const [target, setTarget] = useState(""),
    [policy, setPolicy] = useState("rename"),
    [preview, setPreview] = useState<{
      transfer_id: string;
      preview_token: string;
      notes: Array<{ title: string; path: string }>;
    }>();
  const [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  return (
    <div className="file-row">
      <h3>导入便携笔记包</h3>
      <ErrorMessage message={error} />
      <label>
        目标目录
        <select
          className="form-input"
          value={target}
          disabled={busy || !!preview}
          onChange={(e) => setTarget(e.target.value)}
        >
          <option value="">待整理</option>
          {data!.folders.map((f) => (
            <option key={f.id} value={f.id}>
              {f.name}
            </option>
          ))}
        </select>
      </label>
      <label>
        同名笔记
        <select
          className="form-input"
          value={policy}
          disabled={busy}
          onChange={(e) => setPolicy(e.target.value)}
        >
          <option value="rename">重命名导入</option>
          <option value="skip">跳过并保留已有笔记链接</option>
        </select>
      </label>
      <input
        type="file"
        aria-label="选择便携笔记包"
        accept=".zip"
        disabled={busy}
        onChange={(e) => {
          const file = e.target.files?.[0];
          e.target.value = "";
          if (!file) return;
          setBusy(true);
          setError("");
          setPreview(undefined);
          void (async () => {
            if (file.size > 64 * 1024 * 1024)
              throw Error("便携笔记包不能超过64MiB");
            const encoded = await new Promise<string>((resolve, reject) => {
              const reader = new FileReader();
              reader.onload = () =>
                resolve(String(reader.result).split(",")[1]);
              reader.onerror = () => reject(Error("文件读取失败"));
              reader.readAsDataURL(file);
            });
            setPreview(
              await write("/imports/prepare", {
                archive_base64: encoded,
                target_folder_id: target || null,
              }),
            );
          })()
            .catch((e) => setError(e.message))
            .finally(() => setBusy(false));
        }}
      />
      {preview && (
        <>
          <p>预检通过：{preview.notes.length} 篇笔记</p>
          {preview.notes.slice(0, 50).map((n) => (
            <p key={n.path}>
              {n.title} · {n.path}
            </p>
          ))}
          <button
            disabled={busy}
            onClick={() => {
              setBusy(true);
              setError("");
              void write(`/imports/${preview.transfer_id}/commit`, {
                preview_token: preview.preview_token,
                conflict_policy: policy,
              })
                .then(async (r) => {
                  setPreview(undefined);
                  await reload();
                  notify(
                    `已导入 ${r.imported.length} 篇，跳过 ${r.skipped.length} 篇`,
                  );
                })
                .catch((e) => setError(e.message))
                .finally(() => setBusy(false));
            }}
          >
            确认导入
          </button>
          <button disabled={busy} onClick={() => setPreview(undefined)}>
            取消
          </button>
        </>
      )}
      {busy && <p role="status">正在处理导入…</p>}
    </div>
  );
}

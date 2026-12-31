import { singleFlight } from "../lib/single-flight";
import { authorization, scopeKey, type Authorization } from "./operations";
import { isNetworkError, requestError } from "../lib/network-errors";
import { local } from "./note-cache";
import { uid } from "./types";

export let boot: any;
export const connection = { online: true, notice: "" };
export const capabilities = () => boot?.capabilities;
export const getLibraryId = (): string => boot?.library_id || "demo";
export const libraryScope = () =>
  boot ? scopeKey(boot) : "demo";
export const getAuthorizationVersion = () => boot?.authorization_version;
export const getLibraryEpoch = () => boot?.library_epoch || "";

export function activeAuthorization(): Authorization {
  const origin = authorization(boot || {});
  // Do not turn missing fields into strings or split an ambiguous storage key.
  if (
    origin.library_id === "demo" ||
    Object.values(origin).some((v) => typeof v !== "string" || !v || /[\s.]/.test(v))
  )
    throw Error("请先连接笔记库");
  return origin;
}

export async function api<T = any>(
  path: string,
  options: RequestInit = {},
  retrySession = true,
): Promise<T> {
  const fail = (cause: unknown): never => {
    const error = requestError(cause, options.signal || undefined);
    if (isNetworkError(error)) connection.online = false;
    throw error;
  };
  // A renewed token may retry the same request only under its original access.
  const access = retrySession && boot ? recoveryScope() : undefined;
  const featureVersion = boot?.capabilities?.feature_state?.version;
  const accountStatus = /^\/providers\/[^/]+\/codex\/status$/.test(path);
  const outbound =
    /^\/(ai\/(scope-preview|questions|analyses|selection\/apply|organization\/(rules|batches|apply))|providers\/[^/]+\/(test|models|codex\/(models|login)))/.test(
      path,
    ) &&
    (options.method === "POST" || path.endsWith("/models"));
  if (outbound && retrySession) {
    const current = (await connect()).capabilities;
    if (
      access !== recoveryScope() ||
      !featureVersion ||
      featureVersion !== current?.feature_state?.version
    )
      throw Error("权限已变化，请刷新并重新确认");
    if (!current.ai && !path.endsWith("/organization/rules"))
      throw Error("AI 调用已停用，输入仍保留");
  }
  const res = await fetch("/api/v1" + path, {
    ...options,
    signal: options.signal || AbortSignal.timeout(15000),
    headers: {
      "Content-Type": "application/json",
      ...(boot ? { "X-CSRF-Token": boot.csrf_token } : {}),
      ...((outbound || accountStatus) && featureVersion
        ? { "X-Feature-Version": featureVersion }
        : {}),
      ...options.headers,
    },
  }).catch(fail);
  const body = await res.json().catch((cause) => {
    if (cause?.name === "SyntaxError")
      return { error: { message: "服务返回了无法解析的响应" } };
    return fail(cause);
  });
  if (
    !res.ok &&
    body.error?.code === "CSRF_FAILED" &&
    retrySession &&
    path !== "/bootstrap"
  ) {
    const fresh = await connect();
    if (
      (access !== undefined && access !== recoveryScope()) ||
      (outbound && featureVersion !== fresh.capabilities?.feature_state?.version)
    )
      throw Error("权限已变化，请重新确认");
    return api<T>(path, options, false);
  }
  if (!res.ok)
    throw Object.assign(new Error(body.error?.message || "请求失败"), {
      code: body.error?.code,
      status: res.status,
    });
  if (!Object.prototype.hasOwnProperty.call(body, "data"))
    throw Error("服务返回了无效响应，请重试");
  return body.data;
}
export const recoveryScope = () =>
  JSON.stringify([
    libraryScope(),
    boot?.authorization_version,
    boot?.capabilities?.management,
  ]);

export function checkAccess(access: string) {
  if (access !== recoveryScope()) throw Error("权限已变化，请重新确认");
}

const sessionListeners = new Set<() => void>();
export function subscribeSession(update: () => void) {
  sessionListeners.add(update);
  return () => { sessionListeners.delete(update); };
}

export function restoreSession(saved: any) {
  boot = saved;
  for (const update of sessionListeners) update();
}

export const connect = singleFlight(async () => {
  restoreSession(await api("/bootstrap"));
  if (!connection.online) connection.notice = "";
  connection.online = true;
  await (await local).put("state", boot, "bootstrap");
  return boot;
});
export async function write(
  path: string,
  data: object = {},
  method = "POST",
  signal?: AbortSignal,
  keepalive = false,
) {
  if (!boot) await connect();
  return api(path, {
    method,
    signal,
    keepalive,
    body: JSON.stringify({
      operation_id: uid(),
      library_epoch: boot.library_epoch,
      ...data,
    }),
  });
}

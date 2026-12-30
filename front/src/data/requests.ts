import { checkScope, receiptPath } from "./operations";
import { confirmScope, type SendPreview } from "../lib/scope-preview";
import { api, boot, connect, libraryScope, write } from "./session";
import { uid } from "./types";

export const batchesPath = "/ai/organization/batches";

// A late response may only clear the operation it sent.
function remember(key: string, value: string) {
  sessionStorage.setItem(key, value);
  return () => {
    if (sessionStorage.getItem(key) === value) sessionStorage.removeItem(key);
  };
}

export function sessionOperation(key: string) {
  const id = sessionStorage.getItem(key) || uid();
  return { id, clear: remember(key, id) };
}

// Ordinary writes and reviewed applications can start over after a client error.
export async function submitOperation<T>(
  key: string,
  send: (id: string) => Promise<T>,
) {
  const { id, clear } = sessionOperation(key);
  try {
    const result = await send(id);
    clear();
    return result;
  } catch (e) {
    const status = (e as { status?: number }).status;
    if (status && status < 500) clear();
    throw e;
  }
}

type QuestionIntent = {
  operation: string;
  library: string;
  version: string;
  authorization: string;
};

// 问题可能已经外发。原上下文和输入沿用旧存储键，旧版的裸操作号也只能查回执。
type DeliveryOptions = { review: boolean; signal?: AbortSignal };
const isOnline = () => globalThis.navigator?.onLine !== false;
export async function submitAI(
  key: string,
  data: object,
  path = "/ai/questions",
  delivery?: DeliveryOptions,
) {
  const request = await prepareAI(key, data, path, delivery?.signal);
  if (request.preview && (delivery?.review ?? true) && !(await confirmScope(request.preview)))
    throw new DOMException("已取消发送，请核对范围后重新预览", "PreviewCancelled");
  return request.send();
}

// 预览与提交共用同一份输入、授权及回执。多批整理先取得各批预览，再统一确认。
export async function prepareAI(
  key: string,
  data: object,
  path: string,
  signal?: AbortSignal,
) {
  if (!isOnline()) throw Error("离线时仅保留输入，请联网后重新预览");
  if (!boot) await connect();
  const raw = sessionStorage.getItem(key);
  const library = libraryScope();
  const version = boot.capabilities?.feature_state?.version;
  const authorization = boot.authorization_version;
  const epoch = boot.library_epoch;
  const pending: QuestionIntent[] = !raw
    ? []
    : raw.startsWith("[")
      ? JSON.parse(raw)
      : [{ operation: raw, library, version: "", authorization: "" }];
  const current = () =>
    libraryScope() === library && sessionStorage.getItem(key) === raw;
  const resultField = path === batchesPath ? "id" : "request_id";
  await connect();
  if (!current()) throw Error("原请求已变化，请重新核对");
  for (const entry of pending) {
    if (entry.library !== library) throw Error("请回到原库核对问题");
    const receipt = await api(
      receiptPath(entry.operation, epoch),
      { cache: "no-store" },
      false,
    );
    if (!current()) throw Error("原请求已变化，请重新核对");
    if (receipt.state === "committed" && receipt.result?.[resultField]) {
      return {
        preview: null,
        async send() {
          if (!current()) throw Error("原请求已变化，请重新核对");
          const rest = pending.filter((p) => p.operation !== entry.operation);
          if (rest.length) sessionStorage.setItem(key, JSON.stringify(rest));
          else sessionStorage.removeItem(key);
          return receipt.result;
        },
      };
    }
    if (receipt.state !== "unknown") throw Error("问题回执待核对，未重发");
  }
  if (pending.length) throw Error("原问题待核对，未重发");
  const allowed = () =>
    current() &&
    version &&
    boot.capabilities?.ai &&
    boot.capabilities.feature_state?.version === version &&
    boot.authorization_version === authorization;
  if (!allowed()) throw Error("权限已变化，请刷新并重新确认");
  const operation = uid();
  const original = JSON.stringify({
    ...data,
    library_id: boot.library_id,
    library_epoch: epoch,
    operation_id: operation,
    authorization_version: authorization,
  });
  const preview = await api<SendPreview>(
    "/ai/scope-preview",
    { method: "POST", body: original, signal },
    false,
  );
  if (!allowed()) throw Error("权限已变化，请重新确认");
  if (!preview.confirmation || !preview.expires || !preview.previews?.length)
    throw Error("预览不可用，已保留输入");
  const send = async () => {
    if (signal?.aborted) throw new DOMException("已停止", "AbortError");
    if (!allowed() || !isOnline()) throw Error("连接或权限已变化，请重新确认");
    const saved = JSON.stringify([{ operation, library, version, authorization }]);
    const clear = remember(key, saved);
    try {
      // 已刷新过授权，禁用通用的 CSRF 自动重试，避免在换证后重送原号。
      const result = await api(
        path,
        {
          method: "POST",
          body: JSON.stringify({
            ...JSON.parse(original),
            confirmation: preview.confirmation,
            expires: preview.expires,
          }),
        },
        false,
      );
      if (!result?.[resultField] || libraryScope() !== library) throw Error();
      clear();
      return result;
    } catch (error) {
      const status = (error as { status?: number }).status;
      if (status && status < 500 && status !== 408) {
        clear();
        throw error;
      }
      throw Error("原问题待核对，再次提交相同输入时会先查原回执。");
    }
  };
  return { preview, send };
}

// Keep the same operation after an uncertain response; a retry recovers its receipt.
export async function writeRecoverable(
  path: string,
  data: object,
  context: string,
  delivery?: DeliveryOptions,
) {
  if (!boot) await connect();
  const key = `gulunote.request.${JSON.stringify([boot.library_epoch, path, context, data])}`;
  if (path === "/ai/questions") return submitAI(key, data, path, delivery);
  return submitOperation(key, (operation_id) =>
    write(path, { ...data, operation_id }),
  );
}

async function receipt(body: any) {
  const answer = await api(
    receiptPath(body.operation_id, body.library_epoch),
    {},
    false,
  );
  return answer.state === "committed" ? answer.result : undefined;
}
export async function submit(
  path: string,
  method: string,
  body: any,
  wasSent = false,
) {
  const request = () =>
    api(path, { method, body: JSON.stringify(body) }, false);
  if (wasSent) {
    const known = await receipt(body);
    if (known) return known;
  }
  try {
    return await request();
  } catch (e) {
    const error = e as { status?: number; code?: string };
    if (error.status && error.status < 500 && error.code !== "CSRF_FAILED")
      throw e;
    const current = await connect();
    checkScope(current, body);
    return (await receipt(body)) ?? request();
  }
}

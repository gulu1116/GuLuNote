type CodedError = Error & { code?: string; retryable?: boolean };

export function isNetworkError(error: unknown): boolean {
  const code = (error as CodedError | null)?.code;
  return code === "NETWORK_UNAVAILABLE" || code === "REQUEST_TIMEOUT";
}

export function requestError(error: unknown, signal?: AbortSignal): Error {
  const original = error as Error;
  if (signal?.aborted && original?.name !== "TimeoutError") return original;
  const timeout = original?.name === "TimeoutError";
  if (!timeout && original?.name !== "TypeError") return original;
  return Object.assign(
    new Error(
      timeout
        ? "服务器响应超时，连接恢复后会自动重试。已保存的本机草稿仍保留。"
        : "暂时无法连接服务器，请确认部署电脑在线且局域网访问已开启。连接恢复后会自动重试，已保存的本机草稿仍保留。",
    ),
    {
      code: timeout ? "REQUEST_TIMEOUT" : "NETWORK_UNAVAILABLE",
      retryable: true,
    },
  );
}

export function readDenied(error: unknown) {
  const status = (error as { status?: number } | null)?.status;
  return status === 401 || status === 403;
}

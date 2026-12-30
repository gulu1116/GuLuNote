// 需要用户确认的操作统一走应用内确认框；界面尚未挂载（如单元测试）时退回浏览器确认。
export type ConfirmRequest = {
  title: string;
  message: string;
  detail?: string[];
  confirm: string;
  cancel?: string;
  danger?: boolean;
};
export type TextRequest = ConfirmRequest & {
  input: { label: string; optional?: boolean; maxLength: number };
};
type Host = (
  request: ConfirmRequest | TextRequest,
) => Promise<boolean | string>;
let host: Host | null = null;
export function registerConfirm(next: Host) {
  host = next;
  return () => {
    if (host === next) host = null;
  };
}
export async function ask(request: ConfirmRequest): Promise<boolean> {
  if (host) return (await host(request)) === true;
  const message = [request.message, ...(request.detail || [])].join("\n");
  return typeof confirm === "function"
    ? confirm(message)
    : window.confirm(message);
}
export async function askText(request: TextRequest) {
  const result = host
    ? await host(request)
    : window.prompt(request.input.label);
  return typeof result === "string" ? result.trim() : null;
}
export function confirmDanger(title: string, message: string, confirm = title) {
  return ask({ title, message, confirm, danger: true });
}

export function discard(
  message = "有尚未保存的更改，关闭后不会保留。",
  confirm = "放弃更改",
) {
  return ask({
    title: confirm,
    message,
    confirm,
    cancel: "继续编辑",
    danger: true,
  });
}
// 用户主动取消不是故障：调用方据此不显示错误提示或“重试”。
const cancelledMark = Symbol("cancelled");
export function cancelled(message: string) {
  return Object.assign(Error(message), { [cancelledMark]: true });
}
export function isCancelled(error: unknown) {
  return !!error && typeof error === "object" && cancelledMark in error;
}

// 需要用户确认的操作统一走应用内确认框；界面尚未挂载（如单元测试）时退回浏览器确认。
export type ConfirmRequest = {
  title: string;
  message: string;
  detail?: string[];
  confirm: string;
  cancel?: string;
  danger?: boolean;
};
type Host = (request: ConfirmRequest) => Promise<boolean>;
let host: Host | null = null;
export function registerConfirm(next: Host) {
  host = next;
  return () => {
    if (host === next) host = null;
  };
}
export function ask(request: ConfirmRequest): Promise<boolean> {
  if (host) return host(request);
  return Promise.resolve(
    confirm([request.message, ...(request.detail || [])].join("\n")),
  );
}
// 用户主动取消不是故障：调用方据此不显示错误提示或“重试”。
const cancelledMark = Symbol("cancelled");
export function cancelled(message: string) {
  return Object.assign(Error(message), { [cancelledMark]: true });
}
export function isCancelled(error: unknown) {
  return !!error && typeof error === "object" && cancelledMark in error;
}

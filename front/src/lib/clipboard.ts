// Clipboard API requires a secure context; trusted LAN HTTP still supports user-initiated copy.
export async function copyText(value: string) {
  if (navigator.clipboard) {
    try {
      await navigator.clipboard.writeText(value);
      return;
    } catch {
      /* Use the browser selection fallback. */
    }
  }
  const active = document.activeElement as HTMLElement | null;
  const input = document.createElement("textarea");
  input.value = value;
  input.setAttribute("readonly", "");
  input.style.cssText = "position:fixed;left:-10000px;top:0;opacity:0";
  document.body.append(input);
  input.select();
  try {
    if (!document.execCommand("copy"))
      throw Error("复制失败，请手动选择内容复制");
  } finally {
    input.remove();
    active?.focus({ preventScroll: true });
  }
}

const extensions = new Set(
  "txt md py js ts jsx tsx json yaml yml toml xml html css scss sql sh bash c h cpp hpp java rs go rb php swift kt ini conf log".split(
    " ",
  ),
);
export const canPreviewText = (name: string) =>
  extensions.has(name.split(".").at(-1)?.toLowerCase() || "");

export function decodeText(bytes: Uint8Array): string {
  const encoding =
    bytes[0] === 0xff && bytes[1] === 0xfe
      ? "utf-16le"
      : bytes[0] === 0xfe && bytes[1] === 0xff
        ? "utf-16be"
        : "utf-8";
  let text: string;
  try {
    text = new TextDecoder(encoding, { fatal: true }).decode(bytes);
  } catch {
    throw Error("无法可靠识别文本编码，请下载原文件查看。");
  }
  if (/[\u0000-\u0008\u000b\u000c\u000e-\u001f]/.test(text))
    throw Error("此文件含有二进制内容，请下载原文件查看。");
  return text;
}

export type WritingCommand = {
  kind: "reference" | "block";
  apply: (markdown: string) => void;
};
export function shortcut(
  prefix: string,
  input: string,
  code: boolean,
  composing: boolean,
): WritingCommand["kind"] | undefined {
  if (code || composing) return;
  if (input === "[" && prefix.endsWith("[") && !prefix.endsWith("\\["))
    return "reference";
  if (input === "/" && /^ {0,3}$/.test(prefix)) return "block";
}
// The typed trigger is already in the document when the menu opens.
export function commandRange(kind: WritingCommand["kind"], at: number, current: boolean) {
  if (!current) throw Error("插入位置已变化，请重新选择");
  return { from: kind === "reference" ? at - 1 : at, to: at + 1 };
}

export function takeFiles(data: DataTransfer | null, accept: (files: File[]) => void) {
  if (!data?.files?.length) return false;
  accept(Array.from(data.files));
  return true;
}

export function autoLink(id: string, title: string) {
  return (
    "[" +
    (title.replace(/[\r\n[\]\\]/g, "") || "笔记") +
    "](note:" +
    id +
    ' "自动标题")'
  );
}
export const blocks = [
  ["小标题", "## 小标题"],
  ["待办", "- [ ] 待办"],
  ["引用", "> 引用"],
  ["代码", "\x60\x60\x60\n代码\n\x60\x60\x60"],
  ["表格", "| 标题 | 内容 |\n| --- | --- |\n|   |   |"],
  ["分隔线", "---\n"],
];

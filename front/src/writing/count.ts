// 页面只计算当前编辑稿，不把复制、同步和恢复当作本次冲刺输入。
export function wordCount(markdown: string) {
  const visible = markdown
    .replace(
      /^ {0,3}(`{3,}|~{3,})[^\n]*\n[\s\S]*?(?:^ {0,3}\1[ \t]*$|(?![\s\S]))/gm,
      " ",
    )
    .replace(/^ {0,3}\d+[.)]\s+/gm, "")
    .replace(/!\[[^\]\n]*\]\([^\n)]*\)/g, " ")
    .replace(/\[([^\]\n]+)\]\([^\n)]*\)/g, " $1 ")
    .replace(/https?:\/\/[^\s<>]+/gi, " ");
  const words =
    /[\u3400-\u9fff\uf900-\ufaff\u{20000}-\u{323af}\u3040-\u30ff\uac00-\ud7a3]|[A-Za-zÀ-ÖØ-öø-ÿ]+[0-9]*(?:[ \t]+[0-9]+)?|[0-9]+/gu;
  let count = 0;
  while (words.test(visible)) count++;
  return count;
}
export type Sprint = {
  start: number;
  end: number;
  added: number;
  baseline: number;
  target: number;
  status: "写作中" | "已达标" | "已到时" | "已放弃";
  final?: number;
};
export function advance(
  s: Sprint,
  old: string,
  next: string,
  now: number,
): Sprint {
  if (s.status !== "写作中") return s;
  if (now >= s.end) return { ...s, status: "已到时", final: wordCount(old) };
  const count = wordCount(next);
  const added = s.added + Math.max(0, count - wordCount(old));
  return added >= s.target
    ? { ...s, added, status: "已达标", final: count }
    : { ...s, added };
}

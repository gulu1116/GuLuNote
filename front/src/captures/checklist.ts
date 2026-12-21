// Transform full lines, keeping quoted text and existing checks intact.
export function asChecklist(text: string, start: number, end: number) {
  const left = start ? text.lastIndexOf("\n", start - 1) + 1 : 0;
  const until = end > start && text[end - 1] === "\n" ? end - 1 : end;
  const right = text.indexOf("\n", until);
  const stop = right < 0 ? text.length : right;
  const lines = text.slice(left, stop).split("\n");
  const changed = lines.map((line) => {
    if (lines.length > 1 && !line.trim()) return line;
    const [, prefix, bullet = "", rest] = line.match(
      /^((?:[ \t]*>[ \t]*)*[ \t]*)((?:[-*+]|\d+[.)])[ \t]+)?(.*)$/s,
    )!;
    if (/^\[[ xX]\](?:[ \t]|$)/.test(rest)) return line;
    return prefix + (bullet || "- ") + "[ ] " + rest;
  });
  const result = changed.join("\n");
  const cursor = Math.min(
    left + result.length,
    start + changed[0].length - lines[0].length,
  );
  return {
    text: text.slice(0, left) + result + text.slice(stop),
    start: end === start ? cursor : left,
    end: end === start ? cursor : left + result.length,
  };
}

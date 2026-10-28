import { unified } from "unified";
import remarkParse from "remark-parse";
import remarkGfm from "remark-gfm";
import type { Root, RootContent } from "mdast";

// Use parsed destinations so literal asset: examples in code remain untouched.
export async function copyPastedAssets(
  source: string,
  copy: (id: string) => Promise<string>,
): Promise<string> {
  const tree = unified().use(remarkParse).use(remarkGfm).parse(source);
  const edits: Array<{ start: number; end: number; id: string }> = [];
  function visit(node: Root | RootContent) {
    if (["image", "link", "definition"].includes(node.type) && "url" in node) {
      const match = /^asset:([a-f0-9-]{36})$/.exec(node.url);
      if (match && node.position) {
        const start = node.position.start.offset!,
          end = node.position.end.offset!;
        const fragment = source.slice(start, end);
        const pattern =
          node.type === "definition"
            ? /\]:\s*<?(asset:[a-f0-9-]{36})/
            : /\]\(\s*<?(asset:[a-f0-9-]{36})/;
        const destination = pattern.exec(fragment);
        if (!destination)
          throw Error("无法安全识别图片引用，请使用附件面板重新插入。");
        const offset =
          start + destination.index + destination[0].indexOf(destination[1]);
        edits.push({
          start: offset,
          end: offset + destination[1].length,
          id: match[1],
        });
      }
    }
    if ("children" in node) node.children.forEach(visit);
  }
  visit(tree);
  const replacements = new Map<string, string>();
  for (const id of new Set(edits.map((edit) => edit.id)))
    replacements.set(id, await copy(id));
  for (const edit of edits.sort((a, b) => b.start - a.start)) {
    source =
      source.slice(0, edit.start) +
      "asset:" +
      replacements.get(edit.id) +
      source.slice(edit.end);
  }
  return source;
}

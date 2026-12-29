import { unified } from "unified";
import remarkParse from "remark-parse";
import remarkGfm from "remark-gfm";
import type { Root, RootContent } from "mdast";
import type { Handle } from "mdast-util-from-markdown";

// Use parsed destinations so literal asset: examples in code remain untouched.
export async function copyPastedAssets(
  source: string,
  copy: (id: string) => Promise<string>,
): Promise<string> {
  // A link label may itself contain a linked image or literal Markdown.
  // Track each node's own destination, then copy in the original tree order.
  const starts = new Map<object, number>();
  const locate: Handle = function ({ start }) {
    starts.set(this.stack[this.stack.length - 1], start.offset);
  };
  const tree = unified()
    .use(remarkParse)
    .use(remarkGfm)
    .data("fromMarkdownExtensions", [
      { exit: { definitionDestination: locate, resourceDestination: locate } },
    ])
    .parse(source);
  const edits: Array<{ start: number; end: number; id: string }> = [];
  function visit(node: Root | RootContent) {
    if (["image", "link", "definition"].includes(node.type) && "url" in node) {
      const match = /^asset:([a-f0-9-]{36})$/.exec(node.url);
      if (match && node.position) {
        let start = starts.get(node);
        if (start !== undefined && source[start] === "<") start++;
        if (start === undefined || !source.startsWith(node.url, start))
          throw Error("无法安全识别图片引用，请使用附件面板重新插入。");
        edits.push({
          start,
          end: start + node.url.length,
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

import { unified } from "unified";
import remarkParse from "remark-parse";
import remarkGfm from "remark-gfm";
import type { Root, RootContent } from "mdast";
import type { Handle } from "mdast-util-from-markdown";

type Destination = { start: number; end: number; id: string };

// The label and title can contain other Markdown. Only the parser knows which
// URL belongs to each link, image or reference definition.
function parseAssets(source: string) {
  const targets = new Map<object, Destination>();
  const locate: Handle = function ({ start, end }) {
    const node = this.stack[this.stack.length - 1];
    if (!("url" in node) || !node.url.startsWith("asset:")) return;
    const angle = source[start.offset] === "<" ? 1 : 0;
    targets.set(node, {
      start: start.offset + angle,
      end: end.offset - angle,
      id: node.url.slice(6),
    });
  };
  const tree = unified()
    .use(remarkParse)
    .use(remarkGfm)
    .data("fromMarkdownExtensions", [
      { exit: { definitionDestination: locate, resourceDestination: locate } },
    ])
    .parse(source);
  return { tree, targets };
}

function replaceAssets(
  source: string,
  edits: Destination[],
  copies: ReadonlyMap<string, string>,
) {
  const parts: string[] = [];
  let cursor = 0;
  for (const { start, end, id } of edits.sort((a, b) => a.start - b.start)) {
    parts.push(source.slice(cursor, start), copies.get(id)!);
    cursor = end;
  }
  parts.push(source.slice(cursor));
  return parts.join("");
}

export function exportAssetLinks(
  source: string,
  paths: ReadonlyMap<string, string>,
) {
  const { targets } = parseAssets(source);
  const edits = [...targets.values()].filter(({ id }) => paths.has(id));
  return replaceAssets(source, edits, paths);
}

function pasteEdits(source: string) {
  const { tree, targets } = parseAssets(source);
  const edits: Destination[] = [];
  function visit(node: Root | RootContent) {
    if (
      "url" in node &&
      /^asset:[a-f0-9-]{36}$/.test(node.url) &&
      node.position
    ) {
      const target = targets.get(node);
      if (!target || source.slice(target.start, target.end) !== node.url)
        throw Error("无法安全识别图片引用，请使用附件面板重新插入。");
      edits.push(target);
    }
    if ("children" in node) node.children.forEach(visit);
  }
  visit(tree);
  return edits;
}

// Leave plain text and multiple cursors to CodeMirror. A decoded-only asset
// destination cannot match its source range, so the same safety check rejects it.
export function sourcePaste(
  text: string,
  paste: (text: string) => Promise<string>,
) {
  if (text.includes("asset:")) return paste(text);
  if (text.includes("&") || text.includes("asset\\:")) {
    try {
      pasteEdits(text);
    } catch (error) {
      return Promise.reject(error);
    }
  }
}

export async function copyPastedAssets(
  source: string,
  copy: (id: string) => Promise<string>,
): Promise<string> {
  // Escaped destinations or character references must still be checked.
  if (!source.includes("asset") && !source.includes("&")) return source;
  const edits = pasteEdits(source);
  if (!edits.length) return source;
  const copies = new Map<string, string>();
  for (const { id } of edits)
    if (!copies.has(id)) copies.set(id, "asset:" + (await copy(id)));
  return replaceAssets(source, edits, copies);
}

import { unified } from "unified";
import remarkParse from "remark-parse";
import type { Root, RootContent } from "mdast";

export function referencedNotes(source: string): Set<string> {
  const tree = unified().use(remarkParse).parse(source);
  const definitions = new Map<string, string>();
  const ids = new Set<string>();
  const walk = (
    node: Root | RootContent,
    action: (node: Root | RootContent) => void,
  ) => {
    action(node);
    if ("children" in node)
      node.children.forEach((child) => walk(child, action));
  };
  walk(tree, (node) => {
    if (node.type === "definition") definitions.set(node.identifier, node.url);
  });
  walk(tree, (node) => {
    const url =
      node.type === "link"
        ? node.url
        : node.type === "linkReference"
          ? definitions.get(node.identifier)
          : "";
    const match = /^note:([a-f0-9-]{36})$/.exec(url || "");
    if (match) ids.add(match[1]);
  });
  return ids;
}

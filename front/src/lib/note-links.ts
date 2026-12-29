import { unified } from "unified";
import remarkParse from "remark-parse";
import type { Link, LinkReference, Root, RootContent } from "mdast";

const parser = unified().use(remarkParse);

export function referencedNotes(source: string): Set<string> {
  const definitions = new Map<string, string>();
  const links: (Link | LinkReference)[] = [];
  function visit(node: Root | RootContent) {
    if (node.type === "definition") definitions.set(node.identifier, node.url);
    if (node.type === "link" || node.type === "linkReference") links.push(node);
    if ("children" in node) node.children.forEach(visit);
  }
  visit(parser.parse(source));
  // Definitions may follow their uses. Resolve links in document order.
  const ids = new Set<string>();
  for (const link of links) {
    const url =
      link.type === "link" ? link.url : definitions.get(link.identifier);
    const match = /^note:([a-f0-9-]{36})$/.exec(url || "");
    if (match) ids.add(match[1]);
  }
  return ids;
}

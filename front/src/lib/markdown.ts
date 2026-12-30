import type { Root, RootContent, Heading, ListItem } from "mdast";
import { defaultSchema } from "rehype-sanitize";
import type * as Hast from "hast";

export const markdownSchema = {
  ...defaultSchema,
  attributes: {
    ...defaultSchema.attributes,
    code: [["className", /^language-./, "math-inline", "math-display"]],
  },
  protocols: {
    ...defaultSchema.protocols,
    href: [...(defaultSchema.protocols?.href || []), "note", "asset"],
    src: [...(defaultSchema.protocols?.src || []), "asset"],
  },
};

// Sanitization prefixes ids against DOM clobbering; keep local links aligned.
export function localAnchors() {
  return (tree: Hast.Root) => {
    const ids = new Set<string>();
    const links: Hast.Properties[] = [];
    function visit(node: Hast.RootContent) {
      if (node.type !== "element") return;
      const { id, href } = node.properties;
      ids.add(id ? String(id) : "");
      if (typeof href === "string" && href.startsWith("#"))
        links.push(node.properties);
      node.children.forEach(visit);
    }
    tree.children.forEach(visit);
    for (const link of links) {
      const target = String(link.href).slice(1);
      if (!ids.has(target) && ids.has("user-content-" + target))
        link.href = "#user-content-" + target;
    }
  };
}

// Transform only the preview tree. The editor's Markdown is never serialized.
export function readingOptions(options: {
  body: string;
  footnotes: boolean;
  toc: boolean;
}) {
  return (tree: Root) => {
    const headings: Heading[] = [];
    function visit(node: RootContent, i: number, siblings: RootContent[]) {
      if (
        !options.footnotes &&
        (node.type === "footnoteReference" ||
          node.type === "footnoteDefinition")
      ) {
        const text = {
          type: "text" as const,
          value: options.body.slice(
            node.position?.start.offset,
            node.position?.end.offset,
          ),
        };
        siblings[i] =
          node.type === "footnoteDefinition"
            ? { type: "paragraph", children: [text] }
            : text;
        return;
      }
      if (node.type === "heading") {
        headings.push(node);
        node.data = {
          ...node.data,
          hProperties: {
            ...node.data?.hProperties,
            id: `heading-${headings.length}`,
          },
        };
      }
      if ("children" in node) node.children.forEach(visit);
    }
    tree.children.forEach(visit);
    const plain = (node: RootContent): string =>
      "value" in node
        ? String(node.value)
        : "children" in node
          ? node.children.map(plain).join("")
          : "";
    if (options.toc && headings.length) {
      const children: ListItem[] = headings.map((h, i) => ({
        type: "listItem",
        spread: false,
        children: [
          {
            type: "paragraph",
            children: [
              {
                type: "link",
                url: `#user-content-heading-${i + 1}`,
                children: [{ type: "text", value: plain(h) }],
              },
            ],
          },
        ],
      }));
      tree.children.unshift({
        type: "list",
        ordered: false,
        spread: false,
        children,
      });
    }
  };
}

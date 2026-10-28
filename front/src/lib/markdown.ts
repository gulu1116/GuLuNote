import type { Root, RootContent, Parent, Heading, ListItem } from "mdast";
import { defaultSchema } from "rehype-sanitize";
import type { Root as HtmlRoot, Element } from "hast";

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
  return (tree: HtmlRoot) => {
    const elements: Element[] = [];
    const visit = (node: HtmlRoot | Element) => {
      for (const child of node.children)
        if (child.type === "element") {
          elements.push(child);
          visit(child);
        }
    };
    visit(tree);
    const ids = new Set(
      elements.map((node) => String(node.properties.id || "")),
    );
    for (const node of elements) {
      const href = node.properties.href;
      if (
        typeof href === "string" &&
        href.startsWith("#") &&
        !ids.has(href.slice(1)) &&
        ids.has("user-content-" + href.slice(1))
      ) {
        node.properties.href = "#user-content-" + href.slice(1);
      }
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
    function visit(node: RootContent | Root): RootContent | Root {
      if (
        !options.footnotes &&
        ["footnoteReference", "footnoteDefinition"].includes(node.type)
      ) {
        const text = {
          type: "text" as const,
          value: options.body.slice(
            node.position?.start.offset,
            node.position?.end.offset,
          ),
        };
        return node.type === "footnoteDefinition"
          ? { type: "paragraph", children: [text] }
          : text;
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
      if ("children" in node) {
        const parent = node as Parent;
        parent.children = parent.children.map(
          (child) => visit(child) as RootContent,
        );
      }
      return node;
    }
    visit(tree);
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

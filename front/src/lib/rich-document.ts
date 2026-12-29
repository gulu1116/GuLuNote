import { Node, type JSONContent } from "@tiptap/core";
import { MarkdownManager } from "@tiptap/markdown";
import StarterKit from "@tiptap/starter-kit";
import { TableKit } from "@tiptap/extension-table";
import TaskList from "@tiptap/extension-task-list";
import TaskItem from "@tiptap/extension-task-item";
import { unified } from "unified";
import remarkParse from "remark-parse";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";
import type { RootContent } from "mdast";

// Unsupported syntax stays as a lossless atom, never parsed as HTML.
export const RawMarkdown = Node.create({
  name: "rawMarkdown",
  group: "block",
  atom: true,
  selectable: true,
  addAttributes: () => ({ source: { default: "" } }),
  parseHTML: () => [],
  renderHTML: ({ node }) => [
    "pre",
    { "data-raw-markdown": "true" },
    node.attrs.source,
  ],
  renderMarkdown: (node) => String(node.attrs?.source || ""),
});
export const richExtensions = [
  StarterKit.configure({
    underline: false,
    link: { openOnClick: false, protocols: ["note", "asset"] },
  }),
  TableKit.configure({ table: { resizable: false } }),
  TaskList,
  TaskItem.configure({
    nested: true,
    a11y: {
      checkboxLabel: (node, checked) =>
        (checked ? "取消完成：" : "标记完成：") +
        (node.textContent || "空待办"),
    },
  }),
  RawMarkdown,
];
const richMarkdown = new MarkdownManager({ extensions: richExtensions });
const parser = unified().use(remarkParse).use(remarkGfm).use(remarkMath);
function supported(n: RootContent): boolean {
  if (
    [
      "html",
      "math",
      "inlineMath",
      "footnoteDefinition",
      "footnoteReference",
      "definition",
      "linkReference",
      "imageReference",
      "image",
    ].includes(n.type)
  )
    return false;
  if (n.type === "code" && (n.lang === "mermaid" || n.meta)) return false;
  return (
    !("children" in n) || n.children.every((c) => supported(c as RootContent))
  );
}
export function parseRichDocument(source: string): JSONContent {
  const frontmatter = source.match(
    /^---\r?\n[\s\S]*?\r?\n(?:---|\.\.\.)(?:\r?\n|$)/,
  )?.[0];
  const body = frontmatter ? source.slice(frontmatter.length) : source;
  const content = parser.parse(body).children.flatMap((n) => {
    const raw = body.slice(n.position!.start.offset!, n.position!.end.offset!);
    return supported(n)
      ? richMarkdown.parse(raw).content || []
      : [{ type: "rawMarkdown", attrs: { source: raw } }];
  });
  if (frontmatter)
    content.unshift({
      type: "rawMarkdown",
      attrs: { source: frontmatter.trimEnd() },
    });
  return {
    type: "doc",
    content: content.length ? content : [{ type: "paragraph" }],
  };
}
export function serializeRichDocument(doc: JSONContent): string {
  return richMarkdown.serialize(doc);
}

export function richDocument(source: string) {
  const content = parseRichDocument(source);
  const original = JSON.stringify(content);
  const last = content.content?.at(-1);
  const tail = last?.type === "paragraph" ? undefined : JSON.stringify(last);
  return {
    content,
    serialize(doc: JSONContent) {
      const end = doc.content?.at(-1);
      // Tiptap adds an empty caret paragraph after a terminal block. Only
      // suppress it while that block is unchanged and nothing follows it.
      if (
        tail &&
        end?.type === "paragraph" &&
        !end.content?.length &&
        JSON.stringify(doc.content?.at(-2)) === tail
      ) {
        doc = { ...doc, content: doc.content!.slice(0, -1) };
        if (JSON.stringify(doc) === original) return source;
        return (
          serializeRichDocument(doc).trimEnd() +
          source.slice(source.trimEnd().length)
        );
      }
      return JSON.stringify(doc) === original
        ? source
        : serializeRichDocument(doc);
    },
  };
}

export function richInsertion(source: string): JSONContent[] {
  const nodes = parseRichDocument(source).content || [];
  return nodes.length === 1 && nodes[0].type === "paragraph"
    ? nodes[0].content || []
    : nodes;
}

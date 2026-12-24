import { HighlightStyle } from "@codemirror/language";
import { tags as t } from "@lezer/highlight";

// 源码模式按阅读排版着色：标题分级、标记符号淡化。颜色取主题变量，深色模式同样清晰。
export const markdownHighlight = HighlightStyle.define([
  { tag: t.heading, fontWeight: "600" },
  { tag: t.heading1, fontSize: "1.5em", fontWeight: "650" },
  { tag: t.heading2, fontSize: "1.3em", fontWeight: "650" },
  { tag: t.heading3, fontSize: "1.15em", fontWeight: "650" },
  {
    tag: [t.heading4, t.heading5, t.heading6],
    fontSize: "1.05em",
    fontWeight: "650",
  },
  {
    tag: [
      t.processingInstruction,
      t.atom,
      t.contentSeparator,
      t.labelName,
      t.escape,
      t.character,
      t.url,
      t.angleBracket,
      t.tagName,
      t.attributeName,
    ],
    color: "var(--md-mark)",
  },
  { tag: t.strong, fontWeight: "650" },
  { tag: t.emphasis, fontStyle: "italic" },
  {
    tag: t.strikethrough,
    textDecoration: "line-through",
    color: "var(--muted)",
  },
  { tag: t.link, color: "var(--accent)" },
  {
    tag: t.monospace,
    fontFamily:
      "ui-monospace, SFMono-Regular, Menlo, Consolas, UiFull, monospace",
    fontSize: "0.92em",
    color: "var(--md-code)",
  },
  { tag: t.quote, color: "var(--sub)" },
  { tag: [t.comment, t.meta], color: "var(--md-mark)", fontStyle: "italic" },
]);

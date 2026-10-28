import { useMemo, useRef } from "react";
import { useEditor, EditorContent } from "@tiptap/react";
import StarterKit from "@tiptap/starter-kit";
type Node = {
  type: string;
  text?: string;
  attrs?: Record<string, unknown>;
  marks?: { type: string }[];
  content?: Node[];
};
function serialize(n: Node): string {
  if (n.type === "text") {
    let t = (n.text || "").replace(/([\\*_`\[\]])/g, "\\$1");
    for (const m of n.marks || [])
      t =
        m.type === "bold"
          ? `**${t}**`
          : m.type === "italic"
            ? `*${t}*`
            : m.type === "strike"
              ? `~~${t}~~`
              : t;
    return t;
  }
  const inner = (n.content || [])
    .map(serialize)
    .join(n.type === "doc" ? "\n\n" : "");
  if (n.type === "heading")
    return "#".repeat(Number(n.attrs?.level) || 2) + " " + inner;
  if (n.type === "hardBreak") return "  \n";
  return inner;
}
export function splitBlocks(value: string) {
  const matches =
    value.match(
      /```[^\n]*\n[\s\S]*?(?:\n```(?:\n|$)|$)|~~~[^\n]*\n[\s\S]*?(?:\n~~~(?:\n|$)|$)|[^\n]+(?:\n(?!\n)[^\n]+)*|\n+/g,
    ) || [];
  return matches.map((raw) => ({
    raw,
    safe:
      /^(#{1,3} )?[^\n]+$/.test(raw) &&
      !/[`*_[\]<>$|~\\]/.test(raw) &&
      !/^\s*([-+>]|\d+[.)])\s/.test(raw) &&
      !/^(asset:|note:)/.test(raw),
  }));
}
function Block({
  raw,
  onChange,
  onSelection,
}: {
  raw: string;
  onChange: (s: string) => void;
  onSelection?: (from: number, to: number) => void;
}) {
  const header = raw.match(/^(#{1,3}) (.*)$/);
  const initial = {
    type: "doc",
    content: [
      {
        type: header ? "heading" : "paragraph",
        ...(header ? { attrs: { level: header[1].length } } : {}),
        content: [{ type: "text", text: header ? header[2] : raw }],
      },
    ],
  };
  const selection = useRef(onSelection);
  selection.current = onSelection;
  const latest = useRef(onChange);
  latest.current = onChange;
  const editor = useEditor(
    {
      extensions: [
        StarterKit.configure({
          blockquote: false,
          bulletList: false,
          orderedList: false,
          codeBlock: false,
          code: false,
          heading: { levels: [1, 2, 3] },
          horizontalRule: false,
          link: false,
          undoRedo: false,
        }),
      ],
      content: initial,
      editorProps: {
        attributes: {
          "aria-label": "富文本内容块",
          role: "textbox",
          "aria-multiline": "true",
        },
      },
      onSelectionUpdate: ({ editor }) => {
        const from = serialize(
          editor.state.doc.cut(0, editor.state.selection.from).toJSON() as Node,
        ).length;
        const to = serialize(
          editor.state.doc.cut(0, editor.state.selection.to).toJSON() as Node,
        ).length;
        selection.current?.(
          Math.min(serialize(editor.getJSON() as Node).length, from),
          Math.min(serialize(editor.getJSON() as Node).length, to),
        );
      },
      onUpdate: ({ editor }) =>
        latest.current(serialize(editor.getJSON() as Node)),
    },
    [],
  );
  return (
    <div className="rich-block">
      <div className="rich-tools">
        <button
          type="button"
          className={editor?.isActive("bold") ? "chosen" : ""}
          onClick={() => editor?.chain().focus().toggleBold().run()}
        >
          加粗
        </button>
        <button
          type="button"
          onClick={() => editor?.chain().focus().toggleItalic().run()}
        >
          斜体
        </button>
      </div>
      <EditorContent editor={editor} />
    </div>
  );
}
export function RichEditor({
  initial,
  onChange,
  onSelection,
}: {
  initial: string;
  onChange: (s: string) => void;
  onSelection?: (from: number, to: number) => void;
}) {
  const blocks = useMemo(() => splitBlocks(initial), []);
  const values = useRef(blocks.map((b) => b.raw));
  return (
    <div className="rich-editor">
      <p className="inline-note">
        简单段落与标题可直接编辑；复杂语法保留为源码块。未编辑的内容保持原样。
      </p>
      {blocks.map((b, i) =>
        /^\n+$/.test(b.raw) ? (
          <div key={i} style={{ height: 8 }} />
        ) : b.safe ? (
          <Block
            key={i}
            raw={b.raw}
            onSelection={(from, to) => {
              const offset = values.current.slice(0, i).join("").length;
              onSelection?.(offset + from, offset + to);
            }}
            onChange={(value) => {
              values.current[i] = value;
              onChange(values.current.join(""));
            }}
          />
        ) : (
          <div className="source-card" key={i}>
            <small>保留源码</small>
            <textarea
              aria-label="复杂块源码"
              defaultValue={b.raw}
              onSelect={(e) => {
                const offset = values.current.slice(0, i).join("").length;
                onSelection?.(
                  offset + e.currentTarget.selectionStart,
                  offset + e.currentTarget.selectionEnd,
                );
              }}
              onChange={(e) => {
                values.current[i] = e.target.value;
                onChange(values.current.join(""));
              }}
            />
          </div>
        ),
      )}
      {!blocks.length && (
        <Block raw=" " onChange={onChange} onSelection={onSelection} />
      )}
    </div>
  );
}

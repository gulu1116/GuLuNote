import { shortcut, type WritingCommand } from "../lib/writing-commands";
import { useEffect, useRef, useState } from "react";
import {
  useEditor,
  EditorContent,
  ReactNodeViewRenderer,
  NodeViewWrapper,
  type NodeViewProps,
} from "@tiptap/react";
import {
  richExtensions,
  RawMarkdown,
  richInsertion,
  richDocument,
  serializeRichDocument,
} from "../lib/rich-document";
import { MarkdownView } from "./MarkdownView";
import { Modal, ErrorMessage } from "./Primitives";

function RawBlock({ node, updateAttributes }: NodeViewProps) {
  const [editing, setEditing] = useState(false);
  const [source, setSource] = useState("");
  return (
    <NodeViewWrapper className="rich-preserved" contentEditable={false}>
      <div className="rich-preserved-head">
        <small>特殊内容</small>
        <button
          type="button"
          className="text-button"
          onClick={() => {
            setSource(node.attrs.source);
            setEditing(true);
          }}
        >
          编辑源码
        </button>
      </div>
      <MarkdownView body={node.attrs.source} />
      {editing && (
        <Modal title="编辑特殊内容" onClose={() => setEditing(false)}>
          <textarea
            className="form-input rich-raw-input"
            aria-label="特殊内容源码"
            value={source}
            onChange={(e) => setSource(e.target.value)}
          />
          <button
            className="primary"
            onClick={() => {
              updateAttributes({ source });
              setEditing(false);
            }}
          >
            应用修改
          </button>
        </Modal>
      )}
    </NodeViewWrapper>
  );
}
export function RichEditor({
  initial,
  onChange,
  onSelection,
  onReady,
  onCommand,
  onFiles,
  onPaste,
  onError,
}: {
  onReady: (insert: ((text: string) => void) | null) => void;
  onCommand?: (c: WritingCommand) => void;
  onFiles: (files: File[]) => void;
  onPaste: (text: string) => Promise<string>;
  onError: (message: string) => void;
  initial: string;
  onChange: (value: string) => void;
  onSelection?: (from: number, to: number) => void;
}) {
  const callbacks = useRef({
    onChange,
    onSelection,
    onCommand,
    onFiles,
    onPaste,
    onError,
  });
  callbacks.current = {
    onCommand,
    onChange,
    onSelection,
    onFiles,
    onPaste,
    onError,
  };
  const [document] = useState(() => richDocument(initial));
  const value = useRef(initial);
  const originalJSON = useRef("");
  const [link, setLink] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [, refresh] = useState(0);
  const editor = useEditor(
    {
      extensions: [
        ...richExtensions.filter((e) => e.name !== "rawMarkdown"),
        RawMarkdown.extend({
          addNodeView: () => ReactNodeViewRenderer(RawBlock),
        }),
      ],
      content: document.content,
      editorProps: {
        handleTextInput: (view, from, to, text) => {
          const issue = callbacks.current.onCommand;
          if (!issue || from !== to || (text !== "[" && text !== "/"))
            return false;
          const pos = view.state.doc.resolve(from);
          const code =
            !!pos.parent.type.spec.code ||
            pos.marks().some((m) => m.type.name === "code");
          const kind = shortcut(
            pos.parent.textBetween(0, pos.parentOffset),
            text,
            code,
            view.composing,
          );
          if (!kind) return false;
          view.dispatch(view.state.tr.insertText(text, from, to));
          const doc = view.state.doc;
          issue({
            kind,
            apply: (markdown) => {
              if (view.isDestroyed || doc !== view.state.doc)
                throw Error("插入位置已变化，请重新选择");
              const start = kind === "reference" ? from - 1 : from;
              if (
                !editor
                  ?.chain()
                  .focus()
                  .insertContentAt(
                    { from: start, to: from + 1 },
                    richInsertion(markdown),
                  )
                  .run()
              )
                throw Error("当前位置无法插入，请切换源码模式");
            },
          });
          return true;
        },
        handlePaste: (view, event) => {
          const files = Array.from(event.clipboardData?.files || []);
          if (files.length) {
            callbacks.current.onFiles(files);
            return true;
          }
          const text = event.clipboardData?.getData("text/plain") || "";
          if (!text) return false;
          const bookmark = view.state.selection.getBookmark();
          const before = view.state.doc;
          void callbacks.current
            .onPaste(text)
            .then((next) => {
              if (view.isDestroyed) return;
              if (view.state.doc !== before)
                throw Error("粘贴期间正文已变化，请重新粘贴");
              const tr = view.state.tr.setSelection(
                bookmark.resolve(view.state.doc),
              );
              view.dispatch(tr);
              editor?.chain().focus().insertContent(richInsertion(next)).run();
            })
            .catch((e) => callbacks.current.onError(e.message));
          return true;
        },
        attributes: {
          "aria-label": "富文本正文",
          role: "textbox",
          "aria-multiline": "true",
          spellcheck: "false",
        },
      },
      onCreate: ({ editor }) => {
        originalJSON.current = JSON.stringify(editor.getJSON());
      },
      onUpdate: ({ editor }) => {
        value.current =
          JSON.stringify(editor.getJSON()) === originalJSON.current
            ? initial
            : document.serialize(editor.getJSON());
        callbacks.current.onChange(value.current);
      },
      onTransaction: () => refresh((n) => n + 1),
      onSelectionUpdate: ({ editor }) => {
        const { from, to, empty } = editor.state.selection;
        if (empty) {
          callbacks.current.onSelection?.(0, 0);
          return;
        }
        // Temporary markers are serialized, never dispatched or saved.
        const a = "\uE000",
          b = "\uE001";
        const tr = editor.state.tr.insertText(b, to).insertText(a, from);
        const marked = serializeRichDocument(tr.doc.toJSON());
        const clean = marked.replace(a, "").replace(b, "");
        if (clean === value.current)
          callbacks.current.onSelection?.(
            marked.indexOf(a),
            marked.indexOf(b) - 1,
          );
        else {
          const text = editor.state.doc.textBetween(from, to, "\n");
          const at = value.current.indexOf(text);
          callbacks.current.onSelection?.(
            at >= 0 && value.current.indexOf(text, at + 1) < 0 ? at : 0,
            at >= 0 && value.current.indexOf(text, at + 1) < 0
              ? at + text.length
              : 0,
          );
        }
      },
    },
    [],
  );
  useEffect(() => {
    onReady(
      editor
        ? (text) => {
            editor.chain().focus().insertContent(richInsertion(text)).run();
          }
        : null,
    );
    return () => onReady(null);
  }, [editor, onReady]);
  if (!editor) return null;
  const button = (
    label: string,
    action: () => void,
    active = false,
    disabled = false,
  ) => (
    <button
      type="button"
      aria-label={label}
      title={label}
      aria-pressed={active}
      className={active ? "chosen" : ""}
      disabled={disabled}
      onMouseDown={(e) => e.preventDefault()}
      onClick={action}
    >
      {label}
    </button>
  );
  return (
    <div className="rich-editor continuous-editor">
      <div className="rich-tools" role="toolbar" aria-label="富文本格式">
        <select
          aria-label="段落样式"
          value={
            editor.isActive("heading")
              ? String(editor.getAttributes("heading").level)
              : "0"
          }
          onChange={(e) =>
            e.target.value === "0"
              ? editor.chain().focus().setParagraph().run()
              : editor
                  .chain()
                  .focus()
                  .setHeading({ level: Number(e.target.value) as 1 | 2 | 3 })
                  .run()
          }
        >
          <option value="0">正文</option>
          {[1, 2, 3, 4, 5, 6].map((n) => (
            <option key={n} value={n}>
              标题 {n}
            </option>
          ))}
        </select>
        {button(
          "加粗",
          () => editor.chain().focus().toggleBold().run(),
          editor.isActive("bold"),
        )}
        {button(
          "斜体",
          () => editor.chain().focus().toggleItalic().run(),
          editor.isActive("italic"),
        )}
        {button(
          "删除线",
          () => editor.chain().focus().toggleStrike().run(),
          editor.isActive("strike"),
        )}
        {button(
          "无序列表",
          () => editor.chain().focus().toggleBulletList().run(),
          editor.isActive("bulletList"),
        )}
        {button(
          "有序列表",
          () => editor.chain().focus().toggleOrderedList().run(),
          editor.isActive("orderedList"),
        )}
        {button(
          "任务列表",
          () => editor.chain().focus().toggleTaskList().run(),
          editor.isActive("taskList"),
        )}
        {button(
          "引用",
          () => editor.chain().focus().toggleBlockquote().run(),
          editor.isActive("blockquote"),
        )}
        {button(
          "行内代码",
          () => editor.chain().focus().toggleCode().run(),
          editor.isActive("code"),
        )}
        {button(
          "代码块",
          () => editor.chain().focus().toggleCodeBlock().run(),
          editor.isActive("codeBlock"),
        )}
        {button(
          "链接",
          () => {
            setError("");
            setLink(editor.getAttributes("link").href || "");
          },
          editor.isActive("link"),
        )}
        {button(
          "插入表格",
          () =>
            editor
              .chain()
              .focus()
              .insertTable({ rows: 3, cols: 3, withHeaderRow: true })
              .run(),
          false,
          editor.isActive("table"),
        )}
        {button(
          "撤销",
          () => editor.chain().focus().undo().run(),
          false,
          !editor.can().undo(),
        )}
        {button(
          "重做",
          () => editor.chain().focus().redo().run(),
          false,
          !editor.can().redo(),
        )}
        {editor.isActive("table") && (
          <div className="rich-table-tools">
            {button("增加行", () => editor.chain().focus().addRowAfter().run())}
            {button("增加列", () =>
              editor.chain().focus().addColumnAfter().run(),
            )}
            {button("删除行", () => editor.chain().focus().deleteRow().run())}
            {button("删除列", () =>
              editor.chain().focus().deleteColumn().run(),
            )}
            {button("删除表格", () =>
              editor.chain().focus().deleteTable().run(),
            )}
          </div>
        )}
      </div>
      <EditorContent editor={editor} />
      {link !== null && (
        <Modal title="编辑链接" onClose={() => setLink(null)}>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              const url = link.trim();
              if (url && !/^(https?:\/\/|mailto:|note:|asset:|#)/i.test(url)) {
                setError("请输入 http、https、邮件或笔记链接");
                return;
              }
              if (url)
                editor
                  .chain()
                  .focus()
                  .extendMarkRange("link")
                  .setLink({ href: url })
                  .run();
              else
                editor
                  .chain()
                  .focus()
                  .extendMarkRange("link")
                  .unsetLink()
                  .run();
              setLink(null);
            }}
          >
            <label>
              链接地址
              <input
                className="form-input"
                autoFocus
                aria-label="链接地址"
                value={link}
                onChange={(e) => setLink(e.target.value)}
                placeholder="https:// 或 note:…"
              />
            </label>
            <p className="inline-note">留空后应用可移除链接。</p>
            <ErrorMessage message={error} />
            <button className="primary">应用链接</button>
          </form>
        </Modal>
      )}
    </div>
  );
}

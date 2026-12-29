import { useLatest } from "../hooks/latest";
import type { Node } from "@tiptap/pm/model";
import { selectionMap, type Range } from "../lib/body-history";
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
} from "../lib/rich-document";
import { MarkdownView } from "./MarkdownView";
import { Modal, ErrorMessage, Icon } from "./Primitives";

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
export function RichEditor(props: {
  onReady: (insert: ((text: string) => void) | null) => void;
  onCommand?: (c: WritingCommand) => void;
  onFiles: (files: File[]) => void;
  onPaste: (text: string) => Promise<string>;
  onError: (message: string) => void;
  initial: string;
  initialRange?: Range;
  history: {
    step: (redo: boolean) => void;
    canUndo: boolean;
    canRedo: boolean;
  };
  onChange: (value: string) => void;
  onSelection?: (from: number, to: number) => void;
}) {
  const { initial, initialRange, history, onReady } = props;
  const callbacks = useLatest(props);
  const [document] = useState(() => richDocument(initial));
  const original = useRef<Node | null>(null);
  const cache = useRef<{
    doc: Node;
    body: string;
    map?: ReturnType<typeof selectionMap>;
  } | null>(null);
  // A ProseMirror document is immutable. Selection and update events for the
  // same document share one serialization and, when needed, one position map.
  function snapshot(doc: Node) {
    if (cache.current?.doc !== doc) {
      const body = original.current?.eq(doc) ? initial : document.serialize(doc.toJSON());
      cache.current = { doc, body };
    }
    return cache.current;
  }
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
        original.current = editor.state.doc;
        cache.current = null;
        if (initialRange) {
          const range = selectionMap(editor.state.doc, initial)(initialRange, true);
          if (range) editor.chain().setTextSelection(range).focus().run();
        }
      },
      onUpdate: ({ editor, transaction }) => {
        // A selection can make trailingNode append its caret target. No input
        // was made; don't create a local draft or start an autosave for it.
        const { doc } = editor.state;
        const before = transaction.before;
        if (
          !transaction.docChanged &&
          before.lastChild?.type.name !== "paragraph" &&
          doc.lastChild?.type.name === "paragraph" &&
          !doc.lastChild.content.size &&
          doc.childCount === before.childCount + 1 &&
          doc.content.cut(0, before.content.size).eq(before.content)
        )
          return;
        callbacks.current.onChange(snapshot(doc).body);
      },
      onTransaction: () => refresh((n) => n + 1),
      onSelectionUpdate: ({ editor }) => {
        const view = snapshot(editor.state.doc);
        view.map ??= selectionMap(view.doc, view.body);
        const range = view.map(editor.state.selection);
        if (range) callbacks.current.onSelection?.(range.from, range.to);
        else callbacks.current.onSelection?.(0, 0);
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
  const mod = navigator.platform.includes("Mac") ? "⌘" : "Ctrl+";
  // 常用格式用图标按钮，名称和快捷键放在提示里；表格操作仍用文字说明。
  const button = (
    label: string,
    action: () => void,
    active = false,
    disabled = false,
    icon?: string,
    keys?: string,
  ) => (
    <button
      type="button"
      aria-label={label}
      title={keys ? `${label}（${mod}${keys}）` : label}
      aria-pressed={active}
      className={(active ? "chosen" : "") + (icon ? " rich-icon" : "")}
      disabled={disabled}
      onMouseDown={(e) => e.preventDefault()}
      onClick={action}
    >
      {icon ? <Icon name={icon} /> : label}
    </button>
  );
  const divider = <span className="rich-divider" aria-hidden="true" />;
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
        {divider}
        {button(
          "加粗",
          () => editor.chain().focus().toggleBold().run(),
          editor.isActive("bold"),
          false,
          "bold",
          "B",
        )}
        {button(
          "斜体",
          () => editor.chain().focus().toggleItalic().run(),
          editor.isActive("italic"),
          false,
          "italic",
          "I",
        )}
        {button(
          "删除线",
          () => editor.chain().focus().toggleStrike().run(),
          editor.isActive("strike"),
          false,
          "strike",
          "Shift+S",
        )}
        {button(
          "行内代码",
          () => editor.chain().focus().toggleCode().run(),
          editor.isActive("code"),
          false,
          "code",
          "E",
        )}
        {divider}
        {button(
          "无序列表",
          () => editor.chain().focus().toggleBulletList().run(),
          editor.isActive("bulletList"),
          false,
          "list",
          "Shift+8",
        )}
        {button(
          "有序列表",
          () => editor.chain().focus().toggleOrderedList().run(),
          editor.isActive("orderedList"),
          false,
          "ordered",
          "Shift+7",
        )}
        {button(
          "任务列表",
          () => editor.chain().focus().toggleTaskList().run(),
          editor.isActive("taskList"),
          false,
          "tasks",
          "Shift+9",
        )}
        {button(
          "引用",
          () => editor.chain().focus().toggleBlockquote().run(),
          editor.isActive("blockquote"),
          false,
          "quote",
          "Shift+B",
        )}
        {button(
          "代码块",
          () => editor.chain().focus().toggleCodeBlock().run(),
          editor.isActive("codeBlock"),
          false,
          "code-block",
          "Alt+C",
        )}
        {divider}
        {button(
          "链接",
          () => {
            setError("");
            setLink(editor.getAttributes("link").href || "");
          },
          editor.isActive("link"),
          false,
          "link",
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
          "table",
        )}
        {divider}
        {button(
          "撤销",
          () => history.step(false),
          false,
          !history.canUndo,
          "undo",
          "Z",
        )}
        {button(
          "重做",
          () => history.step(true),
          false,
          !history.canRedo,
          "redo",
          "Shift+Z",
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

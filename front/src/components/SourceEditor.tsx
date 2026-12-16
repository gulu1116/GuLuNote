import { useEffect, useRef } from "react";
import { EditorView, keymap, placeholder } from "@codemirror/view";
import { Annotation, EditorState, Transaction } from "@codemirror/state";
import { markdown } from "@codemirror/lang-markdown";
import {
  defaultKeymap,
  history,
  historyKeymap,
  indentWithTab,
} from "@codemirror/commands";
import {
  syntaxHighlighting,
  defaultHighlightStyle,
} from "@codemirror/language";
const externalUpdate = Annotation.define<boolean>();
export function SourceEditor({
  value,
  onChange,
  onComposition,
  onSave,
  highlight,
  line,
  onFiles,
  onPaste,
  onError,
  onReady,
  onSelectionChange,
}: {
  value: string;
  onChange: (s: string) => void;
  onComposition: (b: boolean) => void;
  onSave: () => void;
  highlight?: string;
  line?: number;
  onFiles: (files: File[]) => void;
  onPaste?: (text: string) => Promise<string>;
  onError?: (message: string) => void;
  onSelectionChange?: (
    selection: {
      from: number;
      to: number;
      text: string;
      prefix: string;
    } | null,
  ) => void;
  onReady?: (insert: ((text: string) => void) | null) => void;
}) {
  const ref = useRef<HTMLDivElement>(null),
    view = useRef<EditorView | null>(null);
  const latest = useRef({
    onChange,
    onComposition,
    onSave,
    onFiles,
    onPaste,
    onError,
    onSelectionChange,
  });
  latest.current = {
    onChange,
    onComposition,
    onSave,
    onFiles,
    onPaste,
    onError,
    onSelectionChange,
  };
  useEffect(() => {
    const editor = new EditorView({
      parent: ref.current!,
      state: EditorState.create({
        doc: value,
        extensions: [
          markdown(),
          history(),
          syntaxHighlighting(defaultHighlightStyle),
          keymap.of([
            {
              key: "Mod-s",
              run: () => {
                latest.current.onSave();
                return true;
              },
            },
            ...defaultKeymap,
            ...historyKeymap,
            indentWithTab,
          ]),
          EditorView.lineWrapping,
          placeholder("把新的想法写在这里…"),
          EditorView.contentAttributes.of({
            "aria-label": "笔记 Markdown 内容",
            spellcheck: "false",
          }),
          EditorView.updateListener.of((update) => {
            if (update.selectionSet || update.docChanged) {
              const { from, to } = update.state.selection.main;
              latest.current.onSelectionChange?.(
                from === to
                  ? null
                  : {
                      from,
                      to,
                      text: update.state.doc.sliceString(from, to),
                      prefix: update.state.doc.sliceString(0, from),
                    },
              );
            }
            if (
              update.docChanged &&
              !update.transactions.some((t) => t.annotation(externalUpdate))
            )
              latest.current.onChange(update.state.doc.toString());
          }),
          EditorView.domEventHandlers({
            compositionstart: () => {
              latest.current.onComposition(true);
            },
            compositionend: () => {
              latest.current.onComposition(false);
            },
            paste: (e) => {
              const files = Array.from(e.clipboardData?.files || []);
              if (files.length) {
                latest.current.onFiles(files);
                return true;
              }
              const text = e.clipboardData?.getData("text/plain") || "";
              if (text.includes("asset:") && latest.current.onPaste) {
                const original = editor.state.doc;
                const { from, to } = editor.state.selection.main;
                void latest.current
                  .onPaste(text)
                  .then((content) => {
                    if (!editor.dom.isConnected) return;
                    if (editor.state.doc !== original)
                      throw Error(
                        "复制资源期间正文已改变，请重新粘贴；现有内容已保留。",
                      );
                    editor.dispatch({
                      changes: { from, to, insert: content },
                      selection: { anchor: from + content.length },
                      scrollIntoView: true,
                    });
                  })
                  .catch((e) => latest.current.onError?.(e.message));
                return true;
              }
              return false;
            },
            drop: (e) => {
              const files = Array.from(e.dataTransfer?.files || []);
              if (files.length) {
                latest.current.onFiles(files);
                return true;
              }
              return false;
            },
          }),
          EditorView.theme({
            "&": {
              fontSize: "var(--reading-size, 16px)",
              minHeight: "180px",
              background: "transparent",
            },
            ".cm-content": {
              fontFamily: "ui-monospace, monospace, Ui",
              lineHeight: "1.7",
              padding: "18px 0",
              caretColor: "var(--ink)",
            },
            ".cm-line": { padding: "0" },
            "&.cm-focused": { outline: "none" },
            ".cm-selectionBackground, &.cm-focused .cm-selectionBackground": {
              background: "var(--soft)",
            },
            ".cm-cursor": { borderLeftColor: "var(--ink)" },
          }),
        ],
      }),
    });
    view.current = editor;
    onReady?.((text) => {
      const { from, to } = editor.state.selection.main;
      editor.dispatch({
        changes: { from, to, insert: text },
        selection: { anchor: from + text.length },
        scrollIntoView: true,
      });
      editor.focus();
    });
    if (highlight) {
      const doc = editor.state.doc;
      const start =
        line && line > 0 && line <= doc.lines ? doc.line(line).from : 0;
      const i = doc
        .toString()
        .toLowerCase()
        .indexOf(highlight.toLowerCase(), start);
      if (i >= 0)
        editor.dispatch({
          selection: { anchor: i, head: i + highlight.length },
          effects: EditorView.scrollIntoView(i, { y: "center" }),
        });
    }
    return () => {
      onReady?.(null);
      editor.destroy();
      view.current = null;
    };
  }, []);
  useEffect(() => {
    const editor = view.current;
    if (editor && editor.state.doc.toString() !== value && !editor.composing) {
      editor.dispatch({
        changes: { from: 0, to: editor.state.doc.length, insert: value },
        annotations: [
          externalUpdate.of(true),
          Transaction.addToHistory.of(false),
        ],
      });
    }
  }, [value]);
  return <div className="source-block source-editor" ref={ref} />;
}

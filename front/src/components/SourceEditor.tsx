import { shortcut, type WritingCommand } from "../lib/writing-commands";
import { useEffect, useRef } from "react";
import { EditorView, keymap, placeholder } from "@codemirror/view";
import {
  Annotation,
  EditorState,
  Transaction,
  StateEffect,
  MapMode,
  type ChangeSet,
} from "@codemirror/state";
import { markdown, markdownLanguage } from "@codemirror/lang-markdown";
import {
  defaultKeymap,
  history,
  historyKeymap,
  invertedEffects,
  undoDepth,
  redoDepth,
  indentWithTab,
} from "@codemirror/commands";
import { syntaxTree, syntaxHighlighting } from "@codemirror/language";
import { markdownHighlight } from "../lib/markdown-highlight";
const externalUpdate = Annotation.define<boolean>();
// One marker per actual edit. CodeMirror combines the effects of adjacent
// transactions, including groups whose final text equals their starting text.
const sharedEdit = StateEffect.define<null>();

// CodeMirror counts one UTF-16 unit per line break. The shared editor range,
// history and backlink contract all address the original Markdown instead.
const normalized = (text: string) => text.replace(/\r\n?/g, "\n");
function orderedOffsets(raw: string) {
  // ChangeSet and selection endpoints arrive in order. Scan each CRLF once.
  const breaks = /\r\n/g;
  let next = breaks.exec(raw),
    extra = 0;
  return (offset: number) => {
    while (next && next.index < offset + extra) {
      extra++;
      next = breaks.exec(raw);
    }
    return offset + extra;
  };
}
function editorRange(raw: string, range: { from: number; to: number }) {
  const offset = (x: number) => normalized(raw.slice(0, Math.max(0, x))).length;
  return { anchor: offset(range.from), head: offset(range.to) };
}

// CodeMirror history contains LF-only text. Keep the erased non-default
// separators at their original positions in the inverse transaction.
const separator = StateEffect.define<{ at: number; text: string }>({
  map(value, changes) {
    const at = changes.mapPos(value.at, 1, MapMode.TrackAfter);
    return at === null ? undefined : { ...value, at };
  },
});
function removedBreaks(raw: string, changes: ChangeSet, lineBreak: string) {
  const effects: StateEffect<unknown>[] = [];
  const offset = orderedOffsets(raw);
  changes.iterChanges((from, to) => {
    if (from === to) return;
    const deleted = raw.slice(offset(from), offset(to));
    let extra = 0;
    for (const match of deleted.matchAll(/\r\n?|\n/g)) {
      const text = match[0];
      if (text !== lineBreak)
        effects.push(separator.of({ at: from + match.index - extra, text }));
      extra += text.length - 1;
    }
  });
  return effects;
}

function applyChanges(
  raw: string,
  changes: ChangeSet,
  lineBreak: string,
  transactions: readonly Transaction[],
) {
  const restored = new Map<number, string>();
  for (const tr of transactions)
    for (const effect of tr.effects)
      if (effect.is(separator))
        restored.set(effect.value.at, effect.value.text);

  // Retain untouched spans verbatim, even in files with mixed endings.
  let result = "",
    cursor = 0;
  const sourceOffset = orderedOffsets(raw);
  changes.iterChanges((from, to, start, _end, inserted) => {
    result +=
      raw.slice(cursor, sourceOffset(from)) +
      inserted
        .toString()
        .replace(/\n/g, (_, i: number) => restored.get(start + i) ?? lineBreak);
    cursor = sourceOffset(to);
  });
  return result + raw.slice(cursor);
}

function watchMobileCaret(editor: EditorView) {
  const win = editor.dom.ownerDocument?.defaultView;
  if (!win) return;
  // Android WebView 可能同时缩小布局和可视视口。只滚动工作区，不重置 IME 或选区。
  const workspace = editor.dom.closest<HTMLElement>(".workspace");
  const article = editor.dom.closest("article");
  const viewport = win.visualViewport;
  let frame = 0;
  const reveal = () => {
    win.cancelAnimationFrame(frame);
    frame = win.requestAnimationFrame(() => {
      if (!workspace || !editor.hasFocus || win.innerWidth > 767) return;
      const caret = editor.coordsAtPos(editor.state.selection.main.head);
      if (!caret) return;
      const bounds = workspace.getBoundingClientRect();
      const offset = viewport?.offsetTop ?? 0;
      const top = Math.max(bounds.top, offset);
      const bottom = Math.min(
        bounds.bottom,
        offset + (viewport?.height ?? win.innerHeight),
      );
      const margin = Math.min(24, (bottom - top) / 4);
      if (bottom > top && (caret.top < top + margin || caret.bottom > bottom - margin)) {
        workspace.scrollTop += (caret.top + caret.bottom - top - bottom) / 2;
      }
    });
  };
  const observer = new ResizeObserver(reveal);
  if (workspace) observer.observe(workspace);
  if (article) observer.observe(article);
  viewport?.addEventListener("resize", reveal);
  editor.contentDOM.addEventListener("focus", reveal);
  return () => {
    observer.disconnect();
    viewport?.removeEventListener("resize", reveal);
    editor.contentDOM.removeEventListener("focus", reveal);
    win.cancelAnimationFrame(frame);
  };
}

export function SourceEditor({
  value,
  onChange,
  onHistory,
  onComposition,
  onSave,
  highlight,
  line,
  onCommand,
  onFiles,
  onPaste,
  onError,
  onReady,
  onSelectionChange,
  initialRange,
  onDraftDrop,
  onRange,
}: {
  initialRange?: { from: number; to: number };
  onDraftDrop?: (id: string, pos: number) => void;
  onRange?: (from: number, to: number) => void;
  value: string;
  onChange: (s: string, replay?: "undo" | "redo", steps?: number) => void;
  onHistory?: (redo: boolean) => void;
  onComposition: (b: boolean) => void;
  onSave: () => void;
  highlight?: string;
  line?: number;
  onCommand?: (c: WritingCommand) => void;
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
  const source = useRef(value);
  const lineBreak = useRef(value.match(/\r\n?|\n/)?.[0] ?? "\n");
  const latest = useRef({
    onChange,
    onHistory,
    onComposition,
    onSave,
    onCommand,
    onFiles,
    onPaste,
    onError,
    onSelectionChange,
    onDraftDrop,
    onRange,
  });
  latest.current = {
    onChange,
    onHistory,
    onComposition,
    onSave,
    onCommand,
    onFiles,
    onPaste,
    onError,
    onSelectionChange,
    onDraftDrop,
    onRange,
  };
  useEffect(() => {
    const editor = new EditorView({
      parent: ref.current!,
      state: EditorState.create({
        doc: value,
        extensions: [
          // GFM 语法：待办、表格和删除线按笔记实际格式着色。
          markdown({ base: markdownLanguage }),
          // After a page-level undo or mode change the view is new. Only
          // fall back to the shared stack when history() has no local step.
          EditorView.domEventHandlers({
            beforeinput(event, view) {
              const forward = event.inputType === "historyRedo";
              if (
                (!forward && event.inputType !== "historyUndo") ||
                !latest.current.onHistory ||
                (forward ? redoDepth : undoDepth)(view.state)
              )
                return false;
              event.preventDefault();
              latest.current.onHistory(forward);
              return true;
            },
          }),
          history(),
          invertedEffects.of((tr) => {
            const replayingEdit = tr.effects.some((effect) =>
              effect.is(sharedEdit),
            );
            if (!tr.docChanged && !replayingEdit) return [];
            const effects = removedBreaks(
              source.current,
              tr.changes,
              lineBreak.current,
            );
            // A non-default separator replaced by the default is a raw edit
            // even if both documents look identical in the LF-only view.
            // Replaying a group puts one frame on the opposite stack.
            if (
              effects.length ||
              !tr.startState.doc.eq(tr.newDoc) ||
              replayingEdit
            )
              effects.push(sharedEdit.of(null));
            return effects;
          }),
          syntaxHighlighting(markdownHighlight),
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
            const replay = update.transactions.find(
              (t) => t.isUserEvent("undo") || t.isUserEvent("redo"),
            );
            const steps = replay?.effects.filter((effect) =>
              effect.is(sharedEdit),
            ).length;
            if (
              (update.docChanged || steps) &&
              !update.transactions.some((t) => t.annotation(externalUpdate))
            ) {
              const previous = source.current;
              source.current = applyChanges(
                previous,
                update.changes,
                lineBreak.current,
                update.transactions,
              );
              if (source.current !== previous || steps)
                latest.current.onChange(
                  source.current,
                  replay
                    ? replay.isUserEvent("redo")
                      ? "redo"
                      : "undo"
                    : undefined,
                  steps,
                );
            }
            if (update.selectionSet || update.docChanged) {
              const selection = update.state.selection.main;
              const raw = source.current;
              const sourceOffset = orderedOffsets(raw);
              const from = sourceOffset(selection.from);
              const to = sourceOffset(selection.to);
              latest.current.onRange?.(from, to);
              latest.current.onSelectionChange?.(
                from === to
                  ? null
                  : {
                      from,
                      to,
                      text: raw.slice(from, to),
                      prefix: raw.slice(0, from),
                    },
              );
            }
          }),
          EditorView.inputHandler.of((view, from, to, text) => {
            const issue = latest.current.onCommand;
            if (!issue || from !== to || (text !== "[" && text !== "/"))
              return false;
            const line = view.state.doc.lineAt(from);
            const node = syntaxTree(view.state).resolveInner(from, -1);
            const code = !!(
              node.matchContext(["FencedCode"]) ||
              node.name.includes("Code") ||
              node.parent?.name.includes("Code")
            );
            const kind = shortcut(
              view.state.sliceDoc(line.from, from),
              text,
              code,
              view.composing,
            );
            if (!kind) return false;
            view.dispatch({
              changes: { from, to, insert: text },
              selection: { anchor: from + 1 },
            });
            const doc = view.state.doc;
            issue({
              kind,
              apply: (markdown) => {
                if (!view.dom.isConnected || doc !== view.state.doc)
                  throw Error("插入位置已变化，请重新选择");
                const start = kind === "reference" ? from - 1 : from;
                view.dispatch({
                  changes: { from: start, to: from + 1, insert: markdown },
                  selection: { anchor: start + normalized(markdown).length },
                });
                view.focus();
              },
            });
            return true;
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
                      selection: { anchor: from + normalized(content).length },
                      scrollIntoView: true,
                    });
                  })
                  .catch((e) => latest.current.onError?.(e.message));
                return true;
              }
              return false;
            },
            drop: (e) => {
              const draft = e.dataTransfer?.getData("application/gulunote-writing");
              if (draft && latest.current.onDraftDrop) {
                const pos = editor.posAtCoords({ x: e.clientX, y: e.clientY });
                if (pos !== null)
                  latest.current.onDraftDrop(draft, orderedOffsets(source.current)(pos));
                return true;
              }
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
            // 正文用阅读字体，代码片段由高亮样式单独换成等宽字体。
            ".cm-content": {
              fontFamily: "Ui, UiFull, system-ui, sans-serif",
              lineHeight: "1.75",
              padding: "18px 0",
              caretColor: "var(--ink)",
            },
            ".cm-placeholder": { color: "var(--md-mark)" },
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
        selection: { anchor: from + normalized(text).length },
        scrollIntoView: true,
      });
      editor.focus();
    });
    if (initialRange) {
      editor.dispatch({
        selection: editorRange(value, initialRange),
        scrollIntoView: true,
      });
      editor.focus();
    } else if (highlight) {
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
    const stopWatching = watchMobileCaret(editor);
    return () => {
      stopWatching?.();
      onReady?.(null);
      editor.destroy();
      view.current = null;
    };
  }, []);
  useEffect(() => {
    const editor = view.current;
    if (!editor || editor.composing || source.current === value) return;
    source.current = value;
    lineBreak.current = value.match(/\r\n?|\n/)?.[0] ?? "\n";
    if (editor.state.doc.toString() === normalized(value)) {
      // A line-ending-only change keeps the same visible range. Republish
      // its raw offsets without a document transaction or an undo step.
      editor.dispatch({ selection: editor.state.selection });
      return;
    }
    editor.dispatch({
      changes: { from: 0, to: editor.state.doc.length, insert: value },
      selection: initialRange
        ? editorRange(value, initialRange)
        : { anchor: 0 },
      scrollIntoView: !!initialRange,
      annotations: [
        externalUpdate.of(true),
        Transaction.addToHistory.of(false),
      ],
    });
  }, [value]);
  return <div className="source-block source-editor" ref={ref} />;
}

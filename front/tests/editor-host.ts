import { vi } from "vitest";
import type { EditorView, ViewUpdate } from "@codemirror/view";
import type { Transaction, TransactionSpec } from "@codemirror/state";

// Replace only the DOM surface. Run the real EditorState, history, extensions
// and change mapping, then deliver each transaction to the update listeners.
export function editorHost(Editor: typeof EditorView, ready: (view: EditorView) => void) {
  return new Proxy(Editor, {
    construct(_, [config]) {
      const view = {
        state: config.state,
        dom: config.parent,
        focus: vi.fn(),
        destroy: vi.fn(),
        dispatch: (spec: TransactionSpec | Transaction) => {
          const tr: Transaction = "state" in spec ? spec : view.state.update(spec);
          view.state = tr.state;
          const update = {
            startState: tr.startState,
            state: tr.state,
            transactions: [tr],
            changes: tr.changes,
            docChanged: tr.docChanged,
            selectionSet: tr.selection !== undefined,
          } as unknown as ViewUpdate;
          for (const listener of tr.state.facet(Editor.updateListener)) listener(update);
        },
      };
      ready(view as unknown as EditorView);
      return view;
    },
  });
}

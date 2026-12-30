import { expect, it, vi } from "vitest";
import { EditorView } from "@codemirror/view";
import { redo, undo } from "@codemirror/commands";
import { getSchema } from "@tiptap/core";
import { SourceEditor } from "../src/components/SourceEditor";
import { backlinkRange, backlinkURL } from "../src/lib/backlink";
import { selectionMap } from "../src/lib/body-history";
import { richDocument, richExtensions } from "../src/lib/rich-document";

type Range = { from: number; to: number };
const hooks = vi.hoisted(() => ({
  index: 0,
  refs: [] as { current: unknown }[],
  effects: [] as (() => void | (() => void))[],
  mounted: false,
  view: undefined as EditorView | undefined,
  handlers: {} as Parameters<typeof EditorView.domEventHandlers>[0],
}));
vi.mock("react", async (load) => ({
  ...(await load<typeof import("react")>()),
  useRef(value: unknown) {
    return (hooks.refs[hooks.index++] ??= { current: value });
  },
  useEffect(run: () => void, deps: unknown[]) {
    if (!hooks.mounted || deps.length) hooks.effects.push(run);
  },
}));
vi.mock("@codemirror/view", async (load) => {
  const actual = await load<typeof import("@codemirror/view")>();
  const { editorHost } = await import("./editor-host");
  const handlers = actual.EditorView.domEventHandlers;
  vi.spyOn(actual.EditorView, "domEventHandlers").mockImplementation((spec) => {
    if (spec.paste && spec.drop) hooks.handlers = spec;
    return handlers(spec);
  });
  return {
    ...actual,
    EditorView: editorHost(actual.EditorView, (view) => {
      hooks.view = view;
    }),
  };
});

function mount(
  value: string,
  initialRange?: Range,
  input: Partial<Parameters<typeof SourceEditor>[0]> = {},
) {
  hooks.mounted = false;
  hooks.refs = [];
  const changes: string[] = [];
  let range: Range | undefined;
  let selection: { text: string; prefix: string } | null = null;
  let insert: ((text: string) => void) | null = null;
  let cleanup: (() => void) | undefined;
  function render(value: string, initialRange?: Range) {
    hooks.index = 0;
    const element = SourceEditor({
      value,
      initialRange,
      onChange: (raw) => changes.push(raw),
      onRange: (from, to) => {
        range = { from, to };
      },
      onSelectionChange: (next) => {
        selection = next;
      },
      onReady: (fn) => {
        insert = fn;
      },
      onSave: vi.fn(),
      onFiles: vi.fn(),
      onComposition: vi.fn(),
      ...input,
    });
    element.props.ref.current = { isConnected: true };
    for (const effect of hooks.effects.splice(0)) {
      const dispose = effect();
      if (dispose) cleanup = dispose;
    }
    hooks.mounted = true;
  }
  render(value, initialRange);
  const view = hooks.view!;
  const selected = () => {
    const { from, to } = view.state.selection.main;
    return { from, to, text: view.state.sliceDoc(from, to) };
  };
  return {
    view,
    insert: (text: string) => insert!(text),
    changes,
    render,
    selected,
    shared: () => ({ range, selection }),
    close: () => cleanup?.(),
  };
}

it.each(["\n", "\r\n"])(
  "round trips the second occurrence through source, rich text, source and undo (%j)",
  (eol) => {
    const raw = ["# 😀", "", "**重复**", "", "😀重复正文"].join(eol);
    const from = raw.lastIndexOf("重复"),
      to = from + 2;
    const anchor = raw.replace(/\r\n/g, "\n").lastIndexOf("重复");
    const source = mount(raw);
    source.view.dispatch({ selection: { anchor, head: anchor + 2 } });
    expect(source.shared()).toEqual({
      range: { from, to },
      selection: { from, to, text: "重复", prefix: raw.slice(0, from) },
    });
    expect(source.changes).toEqual([]);
    const model = richDocument(raw);
    const doc = getSchema(richExtensions).nodeFromJSON(model.content);
    const map = selectionMap(doc, raw);
    const rich = map(source.shared().range!, true)!;
    expect(doc.textBetween(rich.from, rich.to)).toBe("重复");
    const back = map(rich, false);
    expect(back).toEqual({ from, to });
    source.close();
    const returned = mount(model.serialize(model.content), back);
    expect(returned.selected()).toEqual({
      from: anchor,
      to: anchor + 2,
      text: "重复",
    });
    expect(returned.changes).toEqual([]);
    returned.view.dispatch({
      changes: { from: anchor, to: anchor + 2, insert: "修改" },
    });
    expect(returned.changes).toEqual([
      raw.slice(0, from) + "修改" + raw.slice(to),
    ]);
    returned.render(returned.changes[0]);
    expect(undo(returned.view)).toBe(true);
    expect(returned.changes.at(-1)).toBe(raw);
    expect(returned.shared().range).toEqual({ from, to });
    expect(returned.selected()).toEqual({
      from: anchor,
      to: anchor + 2,
      text: "重复",
    });
    returned.close();
  },
);

it.each(["\n", "\r\n"])(
  "selects either exact UTF-16 backlink after mount and external replacement (%j)",
  (eol) => {
    const prefix = "长".repeat(390) + "😀";
    const match = "[旧名][id]";
    const lead = ["# 标题", "", "前一段", ""].join(eol);
    const raw = lead + prefix + match + " " + match + eol + match;
    for (const column of [prefix.length, prefix.length + match.length + 1]) {
      const params = new URL(
        backlinkURL("note", "3", {
          line: 4,
          column,
          match,
          excerpt: "",
          heading: "",
        }),
        "http://localhost",
      ).searchParams;
      const range = backlinkRange(raw, "3", params)!;
      expect(range).toEqual({
        from: lead.length + column,
        to: lead.length + column + match.length,
      });
      const anchor = lead.replace(/\r\n/g, "\n").length + column;
      for (const replace of [false, true]) {
        const editor = replace ? mount("旧正文") : mount(raw, range);
        if (replace) editor.render(raw, range);
        expect(editor.selected()).toEqual({
          from: anchor,
          to: anchor + match.length,
          text: match,
        });
        expect(editor.shared().range).toEqual(range);
        expect(editor.changes).toEqual([]);
        expect(undo(editor.view)).toBe(false);
        editor.close();
      }
      const moved = raw.slice(0, range.from) + "变动" + raw.slice(range.to);
      for (const [body, revision] of [
        [raw, "4"],
        [moved, "3"],
      ]) {
        const hit = backlinkRange(body, revision, params);
        expect(hit).toBeNull();
        const editor = mount(body, hit ?? undefined);
        expect(editor.selected().text).toBe("");
        expect(editor.changes).toEqual([]);
        editor.close();
        const updated = mount("旧段", { from: 0, to: 2 });
        updated.render(body, hit ?? undefined);
        expect(updated.selected().text).toBe("");
        expect(updated.changes).toEqual([]);
        updated.close();
      }
    }
  },
);

it("remaps a multiline selection on line-ending-only updates without replacing the document", () => {
  const raw = "😀头\n前文\n尾句";
  const editor = mount(raw);
  editor.view.dispatch({
    selection: { anchor: raw.indexOf("前"), head: raw.length },
  });
  const original = editor.view.state.doc;
  for (const body of [raw.replace(/\n/g, "\r\n"), raw]) {
    editor.render(body);
    expect(editor.view.state.doc).toBe(original);
    const from = body.indexOf("前"),
      to = body.length;
    expect(editor.shared()).toEqual({
      range: { from, to },
      selection: {
        from,
        to,
        text: body.slice(from),
        prefix: body.slice(0, from),
      },
    });
    expect(editor.selected().text).toBe("前文\n尾句");
    expect(undo(editor.view)).toBe(false);
  }
  expect(editor.changes).toEqual([]);
  editor.close();
});

it("keeps unchanged mixed line endings through a multi-range edit and undo", () => {
  const raw = "首\r\n左\n中\r\n右";
  const editor = mount(raw);
  editor.view.dispatch({
    changes: [
      { from: 2, to: 3, insert: "一" },
      { from: 6, to: 7, insert: "二" },
    ],
  });
  expect(editor.changes).toEqual(["首\r\n一\n中\r\n二"]);
  expect(undo(editor.view)).toBe(true);
  expect(editor.changes.at(-1)).toBe(raw);
  editor.close();
});

it("keeps adjacent CR and LF lines separate when removing their last intervening text", () => {
  const raw = "甲\r乙\n丙";
  const editor = mount(raw);
  editor.view.dispatch({ changes: { from: 2, to: 3 }, selection: { anchor: 3 } });
  editor.insert("丁");
  expect(editor.view.state.doc.toString()).toBe("甲\n\n丁丙");
  expect(editor.changes.at(-1)?.replace(/\r\n?/g, "\n")).toBe("甲\n\n丁丙");
  expect(editor.changes[0].replace(/\r\n?/g, "\n")).toBe("甲\n\n丙");
  expect(undo(editor.view)).toBe(true);
  expect(undo(editor.view)).toBe(true);
  expect(editor.changes.at(-1)).toBe(raw);
  editor.close();
});

it("preserves mixed separators when editing and undoing two emptied lines", () => {
  const raw = "头\r\n甲\rB\n丙\rD\n末";
  const editor = mount(raw);
  editor.view.dispatch({
    changes: [{ from: 4, to: 5 }, { from: 8, to: 9 }],
    selection: { anchor: 4, head: 8 },
  });
  const empty = "头\r\n甲\r\r\n丙\r\r\n末";
  expect(editor.changes.at(-1)).toBe(empty);
  expect(editor.shared().range).toEqual({ from: 5, to: 11 });
  editor.view.dispatch({ changes: { from: 0, to: 0, insert: "😀" } });
  editor.view.dispatch({ changes: { from: 6, to: 10, insert: "改" } });
  expect(editor.changes.at(-1)).toBe("😀头\r\n甲\r改末");
  for (const expected of ["😀" + empty, empty, raw]) {
    expect(undo(editor.view)).toBe(true);
    expect(editor.changes.at(-1)).toBe(expected);
  }
  for (const expected of [empty, "😀" + empty, "😀头\r\n甲\r改末"]) {
    expect(redo(editor.view)).toBe(true);
    expect(editor.changes.at(-1)).toBe(expected);
  }
  editor.close();
});

it("positions the caret after multiline programmatic insertion and restores the original on undo", () => {
  const editor = mount("头\r\n尾", { from: 3, to: 4 });
  editor.insert("😀\r\n新");
  expect(editor.changes).toEqual(["头\r\n😀\r\n新"]);
  expect(editor.selected()).toEqual({ from: 6, to: 6, text: "" });
  expect(editor.shared().range).toEqual({ from: 8, to: 8 });
  expect(undo(editor.view)).toBe(true);
  expect(editor.changes.at(-1)).toBe("头\r\n尾");
  expect(editor.shared().range).toEqual({ from: 3, to: 4 });
  editor.close();
});

it("keeps ordinary source paste native but rejects a lone encoded foreign asset before editing", async () => {
  const onPaste = vi.fn(async () => "不应插入");
  const onError = vi.fn();
  const editor = mount("原文", undefined, { onFiles: vi.fn(), onPaste, onError });
  const { view } = editor;
  const paste = (text: string) =>
    hooks.handlers.paste!.call(view, {
      clipboardData: { files: [], getData: () => text },
    } as unknown as ClipboardEvent, view);
  const id = "11111111-1111-4111-8111-111111111111";
  expect(paste("普通 &amp; [链接](https://local/?a=1&b=2)")).toBe(false);
  expect(paste("`[示例](asset&#58;" + id + ")`")).toBe(false);
  expect(paste("![图](asset&#58;" + id + ")")).toBe(true);
  expect(paste("[图](ass&#101;t:" + id + ")")).toBe(true);
  expect(paste("[图][a]\n\n[a]: asset\\:" + id)).toBe(true);
  await vi.waitFor(() => expect(onError).toHaveBeenCalledTimes(3));
  expect(onError).toHaveBeenCalledWith("无法安全识别图片引用，请使用附件面板重新插入。");
  expect(onPaste).not.toHaveBeenCalled();
  expect(editor.changes).toEqual([]);
  editor.close();
});

it("prefers files over clipboard text and rejects a late asset copy after another edit", async () => {
  const onFiles = vi.fn();
  const onPaste = vi.fn(async () => "已复制");
  const onError = vi.fn();
  const editor = mount("原文", undefined, { onFiles, onPaste, onError });
  const { view } = editor;
  const file = new File(["a"], "a.txt");
  const paste = (text: string, files: File[] = []) =>
    hooks.handlers.paste!.call(view, {
      clipboardData: { files, getData: () => text },
    } as unknown as ClipboardEvent, view);
  expect(paste("普通内容")).toBe(false);
  expect(paste("asset:1", [file])).toBe(true);
  const dataTransfer = { files: [file], getData: () => "" };
  expect(hooks.handlers.drop!.call(view, { dataTransfer } as unknown as DragEvent, view)).toBe(true);
  expect(onFiles.mock.calls).toEqual([[[file]], [[file]]]);
  expect(onPaste).not.toHaveBeenCalled();
  expect(paste("asset:2")).toBe(true);
  editor.insert("新");
  await vi.waitFor(() => expect(onError).toHaveBeenCalledWith(
    "复制资源期间正文已改变，请重新粘贴；现有内容已保留。",
  ));
  expect(editor.changes).toEqual(["新原文"]);
  expect(paste("asset:3")).toBe(true);
  view.dispatch({ selection: { anchor: 3 } });
  await vi.waitFor(() => expect(editor.changes.at(-1)).toBe("新已复制原文"));
  expect(editor.selected()).toEqual({ from: 4, to: 4, text: "" });
  editor.close();
});

it("replaces both brackets but leaves a stale block command and its trigger alone", () => {
  const onCommand = vi.fn();
  const editor = mount("[", { from: 1, to: 1 }, { onCommand });
  const { view } = editor;
  function type(text: string) {
    const { from, to } = view.state.selection.main;
    return view.state.facet(EditorView.inputHandler).some((handler) =>
      handler(view, from, to, text, () => view.state.update()),
    );
  }
  expect(type("[")).toBe(true);
  const reference = onCommand.mock.calls[0][0];
  expect(reference.kind).toBe("reference");
  reference.apply("目标");
  expect(editor.changes.at(-1)).toBe("目标");
  editor.insert("\n");
  expect(type("/")).toBe(true);
  const block = onCommand.mock.calls[1][0];
  expect(block.kind).toBe("block");
  editor.insert("继续");
  expect(() => block.apply("标题")).toThrow("插入位置已变化，请重新选择");
  expect(editor.changes.at(-1)).toBe("目标\n/继续");
  editor.close();
});

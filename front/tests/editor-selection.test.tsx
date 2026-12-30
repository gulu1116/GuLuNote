import "fake-indexeddb/auto";
import { afterEach, expect, it, vi } from "vitest";
import { act, Children, isValidElement, type ReactNode } from "react";
import { pageRoot } from "./react-host";
import { undo, redo, undoDepth, redoDepth } from "@codemirror/commands";
import type { EditorView } from "@codemirror/view";
import { Transaction } from "@codemirror/state";
import { Editor } from "../src/pages/Editor";
import { SourceEditor } from "../src/components/SourceEditor";
import { backlinkURL } from "../src/lib/backlink";
import { getSchema } from "@tiptap/core";
import { BodyHistory, selectionMap } from "../src/lib/body-history";
import { richDocument, richExtensions } from "../src/lib/rich-document";

const testPage = vi.hoisted(() => ({
  key: "one",
  query: new URLSearchParams(),
  drafts: [] as string[],
  run: vi.fn(),
  cleared: vi.fn(),
  note: {
    id: "source",
    body: "",
    title: "标题",
    tags: [],
    section: "inbox",
    revision: "3",
    folderId: null,
  },
  view: undefined as EditorView | undefined,
  beforeInput: [] as ((e: InputEvent, view: EditorView) => boolean | void)[],
}));
vi.mock("react-router-dom", async (load) => ({
  ...(await load<typeof import("react-router-dom")>()),
  useParams: () => ({ id: testPage.note.id }),
  useSearchParams: () => [testPage.query],
  useLocation: () => ({ key: testPage.key, search: "?" + testPage.query }),
  useNavigate: () => vi.fn(),
  useBlocker: () => ({ state: "unblocked" }),
}));
vi.mock("../src/data/context", () => ({
  useLibrary: () => ({
    data: { notes: [testPage.note], folders: [], assets: [], preferences: {} },
    run: testPage.run,
    notify: vi.fn(),
  }),
}));
vi.mock("../src/components/ResizeHandle", () => ({
  usePanelWidth: () => [400, { value: 400, onChange: vi.fn() }],
  useAvailableWidth: () => 1200,
  ResizeHandle: () => null,
}));
vi.mock("../src/data/repository", async (load) => ({
  ...(await load<typeof import("../src/data/repository")>()),
  demoMode: true,
  getDraft: async () => undefined,
  clearDemoDraft: testPage.cleared,
  putDraft: async (_: string, _title: string, body: string) => {
    testPage.drafts.push(body);
  },
}));
vi.mock("@codemirror/view", async (load) => {
  const actual = await load<typeof import("@codemirror/view")>();
  const { editorHost } = await import("./editor-host");
  const handlers = actual.EditorView.domEventHandlers;
  const pending: typeof testPage.beforeInput = [];
  vi.spyOn(actual.EditorView, "domEventHandlers").mockImplementation((spec) => {
    const handle = spec.beforeinput;
    if (handle) pending.push((event, view) => handle.call(view, event, view));
    return handlers(spec);
  });
  return {
    ...actual,
    EditorView: editorHost(actual.EditorView, (view) => {
      testPage.beforeInput = pending.splice(0);
      testPage.view = view;
    }),
  };
});

// Render the page hooks under React. Only mount the editor slot, preserving
// its real key, capture handler and draft callbacks across rerenders.
function elements(node: ReactNode): any[] {
  const result: any[] = [];
  Children.forEach(node, (child) => {
    if (isValidElement(child)) {
      result.push(child, ...elements((child.props as any).children));
    }
  });
  return result;
}
function Source(props: Parameters<typeof SourceEditor>[0]) {
  const host = SourceEditor(props);
  host.props.ref.current = { isConnected: true };
  return null;
}
let saving: boolean, saveStatus: string;
let openHistory: () => void, restore: (id: string) => Promise<void>;
let grid: any, rich: any, source: any, tabs: any[], warning: boolean;
function Page() {
  const slot = elements(Editor()).find((e) => e.props.onAssistantChange);
  const tree = elements(slot.type(slot.props));
  openHistory = tree.find((e) => e.props.children === "版本历史")?.props.onClick;
  restore = tree.find((e) => e.props.onRestore)?.props.onRestore;
  saving = tree.find((e) => e.props.save && e.props.link).props.disabled;
  saveStatus = tree.find((e) => e.type === "span" && e.props.role === "status").props.children;
  grid = tree.find((e) => e.props.className === "writing-grid").props;
  warning = tree.some(
    (e) => e.props.children === "原命中位置已变化，请核对当前详情。",
  );
  source = tree.find((e) => e.type === SourceEditor);
  rich = tree.find((e) => e.props.history)?.props;
  tabs = tree.filter((e) => e.props.role === "tab");
  return source ? <Source key={source.key} {...source.props} /> : null;
}
let root: ReturnType<typeof pageRoot>;
afterEach(async () => {
  if (root) await act(async () => root.unmount());
  vi.unstubAllGlobals();
});
async function open(body: string, query = new URLSearchParams()) {
  testPage.note = { ...testPage.note, body, revision: "3" };
  testPage.query = query;
  testPage.key = "one";
  testPage.drafts = [];
  testPage.run.mockReset();
  testPage.cleared.mockReset();
  testPage.beforeInput = [];
  root = pageRoot({
    body: { classList: { toggle: vi.fn(), remove: vi.fn() } },
    querySelector: () => null,
  });
  await render();
}
const render = () => act(async () => root.render(<Page />));
it.each([
  ["# 阅读正文", "", "read"],
  ["已有正文", "analysis=1", "read"],
  ["", "", "source"],
  ["  \n", "", "source"],
  ["已有正文", "highlight=正文", "source"],
  ["已有正文", "line=1", "source"],
] as const)("正文 %j，入口 %s，初始模式为 %s", async (body, query, mode) => {
  await open(body, new URLSearchParams(query));
  expect(grid["data-mode"]).toBe(mode);
  expect(testPage.drafts).toHaveLength(0);
});
it("still autosaves at the original deadline after refusing to restore over edits", async () => {
  await open("");
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  try {
    await enter("正在编辑");
    await act(async () => openHistory());
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1250);
      await expect(restore("old")).rejects.toThrow("请先处理本机修改");
      await vi.advanceTimersByTimeAsync(1749);
    });
    expect(testPage.run).not.toHaveBeenCalled();
    expect(testPage.drafts).toEqual(["正在编辑"]);
    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    expect(testPage.run).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
      type: "note.content", body: "正在编辑", manual: false,
    }));
    expect(testPage.cleared).toHaveBeenCalledOnce();
  } finally {
    vi.useRealTimers();
  }
});
it("resets autosave on edits and waits for composition to finish", async () => {
  await open("");
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  const wait = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
  try {
    await enter("甲");
    await wait(2500);
    await enter("乙");
    await wait(2500);
    expect(testPage.run).not.toHaveBeenCalled();
    await act(async () => source.props.onComposition(true));
    await enter("丙");
    await wait(5000);
    await act(async () => source.props.onComposition(false));
    await wait(2999);
    expect(testPage.run).not.toHaveBeenCalled();
    expect(testPage.drafts).toEqual(["甲", "甲乙", "甲乙丙"]);
    await wait(1);
    await wait(5000);
    expect(testPage.run).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
      type: "note.content", body: "甲乙丙", manual: false,
    }));
  } finally {
    vi.useRealTimers();
  }
});

it("首次输入和重新渲染都不会切走当前编辑模式", async () => {
  await open("");
  await enter("正在写作");
  await render();
  expect(grid["data-mode"]).toBe("source");
  await act(async () => tabs[2].props.onClick());
  expect(grid["data-mode"]).toBe("read");
  await act(async () => tabs[1].props.onClick());
  expect(grid["data-mode"]).toBe("source");
  expect(source.props.value).toBe("正在写作");
});
it.each(["saved", "new input", "unchanged"])(
  "keeps the demo save receipt bound to the submitted text through draft cleanup (%s)",
  async (kind) => {
    await open("");
    if (kind !== "unchanged") await enter("新稿");
    let commit!: () => void, clean!: () => void;
    testPage.run.mockImplementation(() => new Promise<void>((resolve) => { commit = resolve; }));
    testPage.cleared.mockImplementation(() => new Promise<void>((resolve) => { clean = resolve; }));
    await act(async () => { source.props.onSave(); });
    expect(saving).toBe(true);
    expect(saveStatus).toBe("正在保存");
    await act(async () => commit());
    expect(testPage.cleared).toHaveBeenCalledTimes(1);
    testPage.note = { ...testPage.note, body: kind === "unchanged" ? "" : "新稿", revision: "4" };
    await render();
    if (kind === "new input") await enter("追加");
    await act(async () => clean());
    expect(saving).toBe(false);
    if (kind === "new input") {
      check("新稿追加", 4);
      expect(saveStatus).toBe("有本机修改");
    } else {
      expect(saveStatus).toBe("已保存在此浏览器，并留下手动版本");
    }
  },
);

it.each(["first", "last", "error"])(
  "keeps the newer save in charge of the draft, busy state and undo history (%s)",
  async (order) => {
    await open("");
    await enter("新稿");
    const originalView = view();
    const pending: Array<(error?: Error) => void> = [];
    testPage.run.mockImplementation(() => new Promise<void>((resolve, reject) => {
      pending.push((error) => error ? reject(error) : resolve());
    }));
    await act(async () => {
      source.props.onSave();
      source.props.onSave();
    });
    expect(pending).toHaveLength(2);
    expect(saving).toBe(true);
    if (order !== "last") {
      await act(async () => pending[0](order === "error" ? Error("早期请求失败") : undefined));
      check("新稿", 2);
      expect(saving).toBe(true);
      expect(testPage.cleared).not.toHaveBeenCalled();
    }
    testPage.note = { ...testPage.note, body: "新稿", revision: "5" };
    await render();
    await act(async () => pending[1]());
    if (order === "last") await act(async () => pending[0]());
    expect(saving).toBe(false);
    expect(testPage.cleared).toHaveBeenCalledTimes(1);
    expect(view()).toBe(originalView);
    check("新稿", 2);
    await key("z");
    check("", 0);
    await key("y");
    check("新稿", 2);
  },
);

const view = () => testPage.view!;
const lf = (text: string) => text.replace(/\r\n/g, "\n");
function check(body: string, from: number, to = from) {
  expect(source.props.value).toBe(body);
  expect(view().state.doc.toString()).toBe(lf(body));
  const sel = view().state.selection.main;
  expect([sel.from, sel.to]).toEqual([
    lf(body.slice(0, from)).length,
    lf(body.slice(0, to)).length,
  ]);
}
async function enter(text: string) {
  await act(async () => {
    const { from, to } = view().state.selection.main;
    view().dispatch({
      changes: { from, to, insert: text },
      selection: { anchor: from + lf(text).length },
    });
  });
}
async function key(key: string) {
  const preventDefault = vi.fn(),
    stopPropagation = vi.fn();
  await act(async () =>
    grid.onKeyDownCapture({
      key,
      ctrlKey: true,
      nativeEvent: {},
      target: {
        closest: (selector: string) => selector.includes(".cm-content"),
      },
      preventDefault,
      stopPropagation,
    }),
  );
  expect(preventDefault).toHaveBeenCalledTimes(1);
  expect(stopPropagation).toHaveBeenCalledTimes(1);
}
const word = "重复";
const request = (column: number, rev = "3") =>
  new URL(
    backlinkURL("source", rev, {
      line: 3,
      column,
      match: word,
      excerpt: "",
      heading: "",
    }),
    "http://localhost",
  ).searchParams;
for (const eol of ["\n", "\r\n"]) {
  it.each(["valid", "stale", "none"])(
    "consumes one backlink before page undo, redo, mode changes and typing " +
      JSON.stringify(eol) +
      " (%s)",
    async (mode) => {
      const raw = ["# 标题", "", "😀重复 重复末"].join(eol);
      const at = raw.lastIndexOf(word);
      await open(
        raw,
        mode === "none" ? undefined : request(5, mode === "stale" ? "2" : "3"),
      );
      if (mode === "valid") check(raw, at, at + word.length);
      else check(raw, 0);
      expect(warning).toBe(mode === "stale");
      await act(async () =>
        view().dispatch({ selection: { anchor: view().state.doc.length } }),
      );
      await enter("甲");
      check(raw + "甲", raw.length + 1);
      await key("z");
      check(raw, raw.length);
      await key("y");
      check(raw + "甲", raw.length + 1);
      await act(async () => tabs[0].props.onClick());
      const model = richDocument(rich.initial);
      const doc = getSchema(richExtensions).nodeFromJSON(model.content);
      const map = selectionMap(doc, rich.initial);
      const position = map(rich.initialRange, true)!;
      const back = map(position, false)!;
      expect(back).toEqual({ from: raw.length + 1, to: raw.length + 1 });
      await act(async () => rich.onSelection(back.from, back.to));
      await act(async () => tabs[1].props.onClick());
      check(raw + "甲", raw.length + 1);
      await enter("乙");
      check(raw + "甲乙", raw.length + 2);
      expect(testPage.drafts).toEqual([
        raw + "甲",
        raw,
        raw + "甲",
        raw + "甲乙",
      ]);
    },
  );
  it(
    "rechecks a fresh request and expires the old position on external replacement " +
      JSON.stringify(eol),
    async () => {
      const raw = ["# 标题", "", "😀重复 重复末"].join(eol);
      const at = raw.lastIndexOf(word);
      await open(raw, request(5));
      check(raw, at, at + 2);
      await act(async () =>
        view().dispatch({ selection: { anchor: view().state.doc.length } }),
      );
      await render();
      check(raw, raw.length);
      testPage.key = "two";
      await render();
      check(raw, at, at + 2);
      const replacement = raw + "新稿";
      testPage.note = { ...testPage.note, body: replacement, revision: "4" };
      await render();
      expect(warning).toBe(true);
      check(replacement, 0);
      testPage.key = "three";
      testPage.query = request(2, "4");
      await render();
      expect(warning).toBe(false);
      check(replacement, raw.indexOf(word), raw.indexOf(word) + 2);
      expect(testPage.drafts).toEqual([]);
    },
  );
}

async function historyAction(mode: string, forward: boolean) {
  if (mode === "keyboard") return key(forward ? "y" : "z");
  await act(async () => {
    if (mode === "commands") {
      expect((forward ? redo : undo)(view())).toBe(true);
    } else {
      const preventDefault = vi.fn();
      const event = {
        inputType: forward ? "historyRedo" : "historyUndo",
        preventDefault,
      } as unknown as InputEvent;
      const index = testPage.beforeInput.findIndex((handle) =>
        handle(event, view()),
      );
      expect(index).toBeGreaterThanOrEqual(0);
      if (mode === "beforeinput")
        expect(index).toBe(testPage.beforeInput.length - 1);
      expect(preventDefault).toHaveBeenCalledTimes(1);
    }
  });
}
for (const first of ["\r\n", "\n"]) {
  const second = first === "\n" ? "\r\n" : "\n";
  it.each(["commands", "beforeinput", "keyboard"])(
    "preserves the removed second separator after " +
      JSON.stringify(first) +
      " via %s",
    async (mode) => {
      const prefix = "😀甲" + first + "乙",
        raw = prefix + second + "丙",
        joined = prefix + "丙";
      await open(raw);
      const from = lf(prefix).length;
      await act(async () =>
        view().dispatch({ selection: { anchor: from, head: from + 1 } }),
      );
      check(raw, prefix.length, prefix.length + second.length);
      await enter("");
      check(joined, prefix.length);
      await historyAction(mode, false);
      check(raw, prefix.length, prefix.length + second.length);
      await historyAction(mode, true);
      check(joined, prefix.length);
      await enter("新");
      check(prefix + "新丙", prefix.length + 1);
      expect(testPage.drafts).toEqual([joined, raw, joined, prefix + "新丙"]);
    },
  );
  it(
    "does not add a second page undo for native undo after " +
      JSON.stringify(first),
    async () => {
      const prefix = "首" + first + "中",
        raw = prefix + second + "尾";
      await open(raw);
      const anchor = lf(prefix).length;
      await act(async () =>
        view().dispatch({ selection: { anchor, head: anchor + 1 } }),
      );
      await enter("");
      await historyAction("beforeinput", false);
      await key("z");
      check(raw, prefix.length, prefix.length + second.length);
      await key("y");
      check(prefix + "尾", prefix.length);
      await historyAction("remounted", false);
      check(raw, prefix.length, prefix.length + second.length);
      expect(testPage.drafts).toEqual([prefix + "尾", raw, prefix + "尾", raw]);
    },
  );
  it(
    "keeps a native group of adjacent deletions as a single page step " +
      JSON.stringify(first),
    async () => {
      const prefix = "首" + first + "中",
        raw = prefix + second + first + "尾";
      await open(raw);
      const anchor = lf(prefix).length;
      await act(async () =>
        view().dispatch({ selection: { anchor, head: anchor + 1 } }),
      );
      await enter("");
      check(prefix + first + "尾", prefix.length);
      await act(async () =>
        view().dispatch({
          changes: { from: anchor, to: anchor + 1 },
          selection: { anchor },
        }),
      );
      check(prefix + "尾", prefix.length);
      await historyAction("commands", false);
      check(raw, prefix.length, prefix.length + second.length);
      await key("y");
      check(prefix + "尾", prefix.length);
      await key("z");
      check(raw, prefix.length, prefix.length + second.length);
      expect(testPage.drafts).toEqual([
        prefix + first + "尾",
        prefix + "尾",
        raw,
        prefix + "尾",
        raw,
      ]);
    },
  );
}

async function replaceFirst(text: string, userEvent: string) {
  await act(async () => {
    view().dispatch({
      selection: { anchor: 0, head: 1 },
      annotations: Transaction.addToHistory.of(false),
    });
    view().dispatch({ ...view().state.replaceSelection(text), userEvent });
  });
}
for (const first of ["\r\n", "\n"]) {
  const second = first === "\n" ? "\r\n" : "\n";
  const prefix = "首" + first + "中",
    raw = prefix + second + "尾",
    joined = prefix + "尾";
  async function removeBreak() {
    await open(raw);
    const anchor = lf(prefix).length;
    await act(async () => {
      view().dispatch({ selection: { anchor, head: anchor + 1 } });
      view().dispatch({
        ...view().state.replaceSelection(""),
        userEvent: "delete.selection",
      });
    });
    check(joined, prefix.length);
  }
  it.each(["input.type", "input.paste"])(
    "keeps shared frames through native same-text %s " + JSON.stringify(first),
    async (event) => {
      const records = vi.spyOn(BodyHistory.prototype, "record");
      try {
        await removeBreak();
        const history = records.mock.instances[0] as unknown as {
          past: unknown[];
          future: unknown[];
        };
        const snapshot = () => {
          const state = view().state,
            { from, to } = state.selection.main;
          return [
            source.props.value,
            from,
            to,
            undoDepth(state),
            redoDepth(state),
            history.past.length,
            history.future.length,
            testPage.drafts.length,
          ];
        };
        const trace = [snapshot()];
        await replaceFirst("首", event);
        trace.push(snapshot());
        await historyAction("beforeinput", false);
        trace.push(snapshot());
        await key("z");
        trace.push(snapshot());
        console.log("same-text", event, JSON.stringify(trace));
        expect(trace).toEqual([
          [joined, 3, 3, 1, 0, 1, 0, 1],
          [joined, 1, 1, 2, 0, 1, 0, 1],
          [joined, 0, 1, 1, 1, 1, 0, 1],
          [raw, 3, 4, 0, 0, 0, 1, 2],
        ]);
        check(raw, prefix.length, prefix.length + second.length);
        await key("y");
        check(joined, 0, 1);
        expect(testPage.drafts).toEqual([joined, raw, joined]);
      } finally {
        records.mockRestore();
      }
    },
  );
  it(
    "keeps shared frames for an LF-equivalent raw separator edit " +
      JSON.stringify(first),
    async () => {
      await open(raw);
      const anchor = lf(prefix).length;
      await act(async () => {
        view().dispatch({ selection: { anchor, head: anchor + 1 } });
        view().dispatch({
          ...view().state.replaceSelection("\n"),
          userEvent: "input.paste",
        });
      });
      const replaced = prefix + first + "尾";
      check(replaced, prefix.length + first.length);
      await historyAction("beforeinput", false);
      check(raw, prefix.length, prefix.length + second.length);
      await key("y");
      check(replaced, prefix.length + first.length);
      expect(testPage.drafts).toEqual([replaced, raw, replaced]);
    },
  );
  it(
    "keeps shared frames until a real edit branches after undo " +
      JSON.stringify(first),
    async () => {
      await removeBreak();
      await replaceFirst("首", "input.type");
      await historyAction("beforeinput", false);
      await key("z");
      check(raw, prefix.length, prefix.length + second.length);
      await replaceFirst("首", "input.paste");
      check(raw, 1);
      await key("y");
      check(joined, 0, 1);
      await key("z");
      check(raw, 1);
      await enter("新");
      await key("y");
      const branched = "首新" + raw.slice(1);
      check(branched, 2);
      expect(testPage.drafts).toEqual([joined, raw, joined, raw, branched]);
    },
  );
  it(
    "keeps shared frames after native redo and mode changes " +
      JSON.stringify(first),
    async () => {
      await removeBreak();
      await replaceFirst("改", "input.paste");
      await replaceFirst("首", "input.paste");
      await replaceFirst("首", "input.paste");
      await historyAction("beforeinput", false);
      check(joined, 0, 1);
      await historyAction("beforeinput", true);
      check(joined, 1);
      await act(async () => tabs[0].props.onClick());
      expect(rich.initialRange).toEqual({ from: 1, to: 1 });
      await act(async () => tabs[1].props.onClick());
      check(joined, 1);
      await key("z");
      const changed = "改" + joined.slice(1);
      check(changed, 0, 1);
      await key("z");
      check(joined, 0, 1);
      await key("z");
      check(raw, prefix.length, prefix.length + second.length);
      expect(testPage.drafts).toEqual([
        joined,
        changed,
        joined,
        changed,
        joined,
        raw,
      ]);
    },
  );
  it(
    "keeps shared frames aligned for grouped edits returning to the same text " +
      JSON.stringify(first),
    async () => {
      await removeBreak();
      const changed = "改" + joined.slice(1);
      await replaceFirst("改", "input.type");
      await replaceFirst("首", "input.type");
      await replaceFirst("改", "input.type");
      await replaceFirst("首", "input.type");
      check(joined, 1);
      expect(undoDepth(view().state)).toBe(2);
      await historyAction("beforeinput", false);
      check(joined, 0, 1);
      await historyAction("beforeinput", true);
      check(joined, 1);
      await key("z");
      check(joined, 0, 1);
      await key("z");
      check(raw, prefix.length, prefix.length + second.length);
      await key("y");
      check(joined, 0, 1);
      await key("y");
      check(joined, 1);
      await enter("新");
      check("首新" + joined.slice(1), 2);
      expect(testPage.drafts).toEqual([
        joined,
        changed,
        joined,
        changed,
        joined,
        raw,
        joined,
        "首新" + joined.slice(1),
      ]);
    },
  );
}

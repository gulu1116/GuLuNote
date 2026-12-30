import { act } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { testRoot, walk } from "./react-host";
import { SelectionRewrite } from "../src/components/SelectionRewrite";
import { SourceDetails, SourceWatch } from "../src/components/SourceWatch";
import { WorkflowRunner } from "../src/components/WorkflowRunner";
import { ProviderChoice } from "../src/components/ProviderChoice";
import { ErrorMessage } from "../src/components/Primitives";
import type { Note } from "../src/data/types";

const calls = vi.hoisted(() => ({
  start: vi.fn(),
  save: vi.fn(),
  api: vi.fn(),
}));
vi.mock("../src/hooks/workflow-job", () => ({
  useWorkflowJob: () => ({ busy: false, start: calls.start }),
}));
vi.mock("../src/data/context", () => ({ useLibrary: () => ({}) }));
vi.mock("../src/data/session", () => ({ api: calls.api }));
vi.mock("../src/data/requests", () => ({ writeRecoverable: vi.fn() }));
vi.mock("../src/data/pending-editor", () => ({
  savePendingEditor: calls.save,
}));
vi.mock("../src/components/MarkdownView", () => ({ AnswerMarkdown: vi.fn() }));
const note = { id: "n", body: "🍎abc", revision: 4 } as Note;
afterEach(() => {
  vi.unstubAllGlobals();
  vi.resetAllMocks();
});

it("saves before preparing the selection and keeps the serialized recovery key stable", async () => {
  const root = testRoot();
  let nodes: any[] = [];
  function Reader() {
    const panel = SelectionRewrite({
      note,
      selection: { from: 2, to: 5, prefix: "🍎", text: "abc" },
      onClose: vi.fn(),
    });
    const props = walk(panel).find((el) => el.type === WorkflowRunner).props;
    nodes = walk(WorkflowRunner(props));
    return null;
  }
  await act(async () => root.render(<Reader />));
  const submit = () =>
    nodes.find((el) => el.props?.className === "primary").props;
  expect(submit().disabled).toBe(true);
  act(() =>
    nodes
      .find((el) => el.type === ProviderChoice)
      .props.onSelect({ id: "p", kind: "mock", revision: 17 }),
  );
  calls.save.mockRejectedValueOnce(Error("无法保存"));
  await act(async () => submit().onClick());
  expect(calls.start).not.toHaveBeenCalled();
  expect(nodes.find((el) => el.type === ErrorMessage).props.message).toBe(
    "无法保存",
  );
  expect(submit().disabled).toBe(false);
  await act(async () => submit().onClick());
  expect(calls.save.mock.calls).toEqual([["n"], ["n"]]);
  expect(calls.start).toHaveBeenCalledOnce();
  expect(JSON.stringify(calls.start.mock.calls[0][0])).toBe(
    '{"workflow":"rewrite","question":"整理成清晰的步骤清单，保留原意。","scope":{"kind":"selected_notes","note_ids":["n"]},"selection":{"start":1,"end":4,"quote":"abc","source_revision":"4","include_context":false},"provider_id":"p","expected_provider_revision":"17","mode":"basic"}',
  );
  act(() => root.unmount());
});

it("keeps source order, hides missing evidence and blocks mixed summaries", async () => {
  const root = testRoot();
  const changed = {
    kind: "note",
    status: "changed",
    note_id: "b",
    excerpt: "before",
    current_excerpt: "after",
  };
  const missing = {
    kind: "note",
    status: "missing",
    note_id: "z",
    excerpt: "hidden",
  };
  const sources = [
    changed,
    missing,
    { kind: "note", status: "current", note_id: "a", excerpt: "stable" },
    changed,
  ];
  calls.api.mockResolvedValueOnce({
    items: [sources, [missing], [...sources, { ...missing, kind: "pdf" }]].map(
      (items, i) => ({ id: String(i), sources: items, state: "changed" }),
    ),
  });
  let nodes: any[] = [];
  function Reader() {
    nodes = walk(SourceWatch({ note }));
    return null;
  }
  await act(async () => root.render(<Reader />));
  const detail = walk(
    SourceDetails(nodes.find((n) => n.type === SourceDetails).props),
  );
  expect(detail).toContain("· 3 项需复核");
  expect(detail).not.toContain("hidden");
  expect(detail).toContain("来源当前不可用，旧摘录已隐藏。");
  expect(
    detail.filter((n) => n.type === "blockquote").map((n) => n.props.children),
  ).toEqual(["before", "after", "stable", "before", "after"]);
  function open(i: number) {
    act(() =>
      nodes
        .filter((n) => n.props?.children === "重新核对并生成总结")
        [i].props.onClick(),
    );
    return nodes.find((n) => n.type === WorkflowRunner).props;
  }
  const first = open(0);
  expect(first.disabled).toBe(false);
  expect(first.scope).toEqual({ kind: "selected_notes", note_ids: ["b", "a"] });
  calls.api.mockResolvedValueOnce({ revision: "8" });
  expect(await first.prepare()).toEqual({
    target_note_id: "n",
    target_revision: "8",
  });
  expect(calls.save).toHaveBeenCalledWith("n");
  expect(calls.save.mock.invocationCallOrder[0]).toBeLessThan(
    calls.api.mock.invocationCallOrder[1],
  );
  expect(open(1).disabled).toBe(true);
  expect(open(2).disabled).toBe(true);
  act(() => root.unmount());
});

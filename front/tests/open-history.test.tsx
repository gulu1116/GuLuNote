import "fake-indexeddb/auto";
import { afterEach, expect, it, vi } from "vitest";
import { act } from "react";
import { pageRoot, walk } from "./react-host";
import { registerConfirm } from "../src/lib/confirm";
import { OrganizationHistory } from "../src/components/OrganizationHistory";
import { ErrorMessage } from "../src/components/Primitives";
import { ProviderChoice } from "../src/components/ProviderChoice";
import { ScopePicker } from "../src/components/ScopePicker";
import { Assistant } from "../src/pages/Assistant";
import { Knowledge } from "../src/pages/Knowledge";
import { Conversations } from "../src/components/Conversations";
import { ConversationMessages } from "../src/components/ConversationMessages";
import { KnowledgeCardView } from "../src/components/KnowledgeCardView";
import { SmartCollections } from "../src/components/SmartCollections";
import { ProjectCard } from "../src/components/ProjectCard";
import { WorkflowRunner } from "../src/components/WorkflowRunner";
import { PdfSources, TaskSourcesPicker } from "../src/components/QuestionSources";
import { SourceDetails } from "../src/components/SourceWatch";

const page = vi.hoisted(() => ({
  tab: "project",
  ai: true,
  epoch: "epoch",
  library: "lib",
  api: vi.fn(),
  write: vi.fn(),
  saveProject: vi.fn(),
  ask: vi.fn(),
  scope: "lib.epoch.1",
  listeners: new Set<() => void>(),
  data: {
    notes: [{ id: "n", title: "source", section: "work" }],
    folders: [],
    tasks: [] as { id: string }[],
    assets: [],
    preferences: {},
  },
}));
vi.mock("../src/data/context", () => ({
  useLibrary: () => ({ data: page.data, reload: async () => {} }),
}));
vi.mock("../src/data/session", () => ({
  api: page.api,
  write: page.write,
  recoveryScope: () => page.scope,
  subscribeSession: (notify: () => void) => {
    page.listeners.add(notify);
    return () => { page.listeners.delete(notify); };
  },
  getLibraryEpoch: () => page.epoch,
  libraryScope: () => page.library + "." + page.epoch,
  capabilities: () => ({ ai: page.ai }),
}));
vi.mock("../src/data/requests", () => ({
  writeRecoverable: page.saveProject,
}));
vi.mock("../src/data/repository", () => ({
  demoMode: false,
  askLibrary: page.ask,
}));
vi.mock("../src/components/ResizeHandle", () => ({
  ResizeHandle: vi.fn(),
  usePanelWidth: () => [400, { value: 400, onChange: vi.fn() }],
  useAvailableWidth: () => 1200,
}));
vi.mock("../src/lib/providers", async (load) => ({
  ...(await load<typeof import("../src/lib/providers")>()),
  providerReady: () => true,
}));
vi.mock("react-router-dom", async (load) => ({
  ...(await load<typeof import("react-router-dom")>()),
  useLocation: () => ({ pathname: "/assistant", search: "" }),
  useNavigate: () => vi.fn(),
  useSearchParams: () => [new URLSearchParams("tab=" + page.tab), vi.fn()],
}));

const turn = {
  id: "one",
  state: "completed",
  created_at: "2026-01-01",
  session_id: "s",
  question: "original",
  result_json: { answer: "answer", citations: ["E1"] },
  evidence: [
    {
      note_id: "n",
      evidence_id: "E1",
      path_json: [],
      excerpt: "private quote",
    },
  ],
};
const history = { items: [turn], next_before: "older" };
const card = {
  id: "one",
  body: "answer",
  kind: "project",
  sources: [{ id: "n", note_id: "n", excerpt: "private quote" }],
  payload: {},
};
const cards = { items: [card], next_offset: null };
const denial = Object.assign(Error("unavailable"), { status: 403 });
const network = Object.assign(Error("network"), {
  code: "NETWORK_UNAVAILABLE",
});
let nodes: any[], root: ReturnType<typeof pageRoot>;
const slot = (type: any) => nodes.find((e) => e.type === type)?.props;
function Chat() {
  nodes = walk(Assistant());
  return null;
}
function Library() {
  nodes = walk(Knowledge());
  return null;
}
const older = () =>
  nodes.find((e) => e.props?.className === "text-button older-messages").props;
const messages = () => slot(ConversationMessages);
const focus = () =>
  act(async () => {
    window.dispatchEvent(new Event("focus"));
  });
const setup = () => {
  page.scope = "lib.epoch.1";
  page.library = "lib";
  page.ai = true;
  page.api.mockReset();
  page.tab = "project";
  page.epoch = "epoch";
  page.data.notes = [{ id: "n", title: "source", section: "work" }];
  page.data.tasks = [];
  const contents = new Map<string, string>();
  contents.set(
    "gulunote.assistant.view",
    JSON.stringify({ id: "s", scope: "all", question: "local input" }),
  );
  const storage = {
    get length() {
      return contents.size;
    },
    key: (i: number) => Array.from(contents.keys())[i],
    removeItem: (k: string) => contents.delete(k),
    getItem: (k: string) => contents.get(k) || null,
    setItem: (k: string, v: string) => contents.set(k, v),
  };
  vi.stubGlobal("sessionStorage", storage);
  vi.stubGlobal("localStorage", storage);
  root = pageRoot();
};
const open = async (chat = true) => {
  setup();
  page.api.mockResolvedValue(chat ? history : cards);
  await act(async () => root.render(chat ? <Chat /> : <Library />));
};
it.each(["library", "epoch"] as const)(
  "keeps unsent questions and selected sources in their original %s across remounts",
  async (field) => {
    setup();
    const original = page[field];
    const key = "gulunote.assistant.view";
    sessionStorage.setItem(key, JSON.stringify({
      id: "s", scope: "selected", selected: ["n"], question: "first draft", title: "first title",
    }));
    page.api.mockResolvedValue(history);
    await act(async () => root.render(<Chat />));
    expect(slot("textarea").value).toBe("first draft");
    await act(async () => root.render(null));

    async function switchTo(id: string) {
      page[field] = id;
      page.scope = page.library + "." + page.epoch + ".1";
      page.api.mockClear();
      await act(async () => root.render(<Chat key={page.scope} />));
    }
    await switchTo("second");
    expect(slot("textarea").value).toBe("");
    expect(messages().entries).toEqual([]);
    expect(page.api).not.toHaveBeenCalled();
    await act(async () => slot("textarea").onChange({ target: { value: "second draft" } }));
    await switchTo(original);
    expect(slot("textarea").value).toBe("first draft");
    expect(JSON.parse(sessionStorage.getItem(key)!)).toMatchObject({ id: "s", selected: ["n"] });
    await switchTo("second");
    expect(slot("textarea").value).toBe("second draft");
    expect(page.api).not.toHaveBeenCalled();
  },
);

function Operations({ noteId }: { noteId?: string }) {
  nodes = walk(OrganizationHistory({ noteId }));
  return null;
}

const applied = (title: string) => ({
  items: [{
    id: title, note_id: "n", created_at: "2026-01-01", can_undo: true,
    payload_json: { title, added_tag_ids: [], before: {}, after: {} },
  }],
});

it.each(["success", "failure"])(
  "keeps a later organization refresh when an older %s arrives last",
  async (outcome) => {
    setup();
    let finish!: () => void;
    page.api.mockReturnValueOnce(new Promise((resolve, reject) => {
      finish = () => outcome === "success" ? resolve(applied("stale")) : reject(Error("stale"));
    })).mockResolvedValue(applied("current"));
    await act(async () => root.render(<Operations noteId="n" />));
    await act(async () => { window.dispatchEvent(new Event("gulunote:organization")); });
    expect(nodes).toContain("current");
    await act(async () => finish());
    expect(nodes).toContain("current");
    expect(nodes).not.toContain("stale");
    expect(slot(ErrorMessage).message).toBe("");
  },
);

it("retires organization titles and undo callbacks when the note or access changes", async () => {
  setup();
  page.write.mockReset();
  const render = (noteId: string) => act(async () => root.render(<Operations noteId={noteId} />));
  page.api.mockResolvedValueOnce(applied("first"));
  await render("n");
  expect(nodes).toContain("first");
  const undo = slot("button").onClick;
  let finish!: (data: unknown) => void;
  page.api.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
  await render("different");
  expect(nodes).not.toContain("first");
  page.api.mockResolvedValueOnce(applied("second"));
  await act(async () => {
    page.scope = "lib.new.1";
    page.listeners.forEach((notify) => notify());
  });
  await act(async () => finish(applied("late")));
  expect(nodes).toContain("second");
  expect(nodes).not.toContain("late");
  await act(async () => undo());
  expect(page.write).not.toHaveBeenCalled();
  expect(page.api.mock.calls.map(([path]) => path)).toEqual(
    ["n", "different", "different"].map((id) => "/ai/organization/operations?note_id=" + id),
  );
});

it.each([true, false])(
  "reads each organization history once after undo and preserves local read failure (%s)",
  async (success) => {
    setup();
    page.write.mockReset().mockResolvedValue({});
    page.api.mockResolvedValue(applied("original"));
    const buttons: (() => Promise<void>)[] = [];
    const errors: string[] = [];
    function History({ id }: { id: number }) {
      nodes = walk(OrganizationHistory({ noteId: id ? "n" : undefined }));
      buttons[id] = slot("button")?.onClick;
      errors[id] = slot(ErrorMessage).message;
      return null;
    }
    await act(async () => root.render(<><History id={0} /><History id={1} /></>));
    page.api.mockClear();
    if (!success) page.api.mockRejectedValueOnce(Error("read failed"));
    await act(async () => buttons[1]());
    expect(page.write).toHaveBeenCalledWith("/ai/organization/operations/original/undo");
    expect(page.api.mock.calls.map(([url]) => url)).toEqual([
      "/ai/organization/operations?note_id=n",
      ...(success ? ["/ai/organization/operations"] : []),
    ]);
    expect(errors).toEqual(["", success ? "" : "read failed"]);
  },
);

afterEach(async () => {
  if (root) await act(async () => root.unmount());
  vi.unstubAllGlobals();
});

it("keeps provider choice current across refresh, stale results and an empty list", async () => {
  setup();
  const key = "gulunote.provider";
  const onSelect = vi.fn();
  const first = { id: "one", kind: "mock" };
  const preferred = { id: "two", kind: "mock" };
  const providers = { items: [first, preferred] };
  const selection = () => slot("select");
  function Choice({ disabled = false, selectedId = "" }) {
    nodes = walk(
      ProviderChoice({
        onSelect,
        needsAgent: true,
        selectedId: selectedId || undefined,
        disabled,
      }),
    );
    return null;
  }
  localStorage.setItem(key, preferred.id);
  page.api.mockResolvedValue(providers);
  await act(async () => root.render(<Choice />));
  expect(selection().value).toBe(preferred.id);
  expect(onSelect).toHaveBeenLastCalledWith(preferred);
  let reply!: (value: typeof providers) => void;
  page.api.mockReturnValueOnce(
    new Promise((resolve) => {
      reply = resolve;
    }),
  );
  await focus();
  page.api.mockResolvedValueOnce({ items: [first] });
  await act(async () => {
    window.dispatchEvent(new Event("gulunote:providers"));
  });
  expect(localStorage.getItem(key)).toBe(first.id);
  await act(async () => reply(providers));
  expect(selection().value).toBe(first.id);
  expect(onSelect).toHaveBeenCalledTimes(2);
  await act(async () => selection().onChange({ target: { value: "" } }));
  expect(onSelect).toHaveBeenLastCalledWith(undefined);
  expect(localStorage.key(1)).toBe(key);
  await act(async () => root.render(<Choice disabled selectedId="two" />));
  await focus();
  expect(page.api).toHaveBeenCalledTimes(3);
  page.api.mockResolvedValueOnce({ items: [] });
  await act(async () => root.render(<Choice />));
  expect(selection().value).toBe("");
  expect(localStorage.length).toBe(1);
  await act(async () => root.render(null));
  await focus();
  expect(page.api).toHaveBeenCalledTimes(4);
});

it("调整问答范围可取消，普通确认保留附件，重新选资料才清除附带选择", async () => {
  setup();
  const key = "gulunote.assistant.view";
  const original = {
    id: "s", scope: "all", question: "未发出的问题", selected: ["n"], archived: true,
    pdfIds: ["a"], pageInputs: { a: "1,3-5" }, taskIds: ["t"], projectIds: ["p"],
    collectionId: "c", includeTasks: true,
  };
  sessionStorage.setItem(key, JSON.stringify(original));
  const saved = () => JSON.parse(sessionStorage.getItem(key)!);
  page.api.mockResolvedValue(history);
  await act(async () => root.render(<Chat />));

  const click = (name: string) => act(async () =>
    nodes.find((el) => el.type === "button" &&
      (el.props["aria-label"] === name || el.props.children === name)).props.onClick(),
  );
  async function adjust() {
    await click("问答设置");
    await click("调整范围");
    await act(async () => slot(ScopePicker).onChange("selected"));
    await act(async () => slot(ScopePicker).onSelect(["other"]));
  }
  await adjust();
  expect(saved()).toMatchObject(original);
  await act(async () => nodes.find((el) => el.props?.title === "问答范围").props.onClose());
  expect(saved()).toMatchObject(original);
  await adjust();
  await click("确认范围");
  const { collectionId: _collection, ...kept } = original;
  expect(saved()).toMatchObject({ ...kept, id: "", scope: "selected", selected: ["other"] });
  expect(saved()).not.toHaveProperty("collectionId");

  await act(async () => messages().reselect("另一问题"));
  expect(slot(ScopePicker).selected).toEqual([]);
  await act(async () => slot(ScopePicker).onSelect(["n"]));
  await click("确认范围");
  expect(saved()).toMatchObject({
    scope: "selected", selected: ["n"], question: original.question, archived: true,
    taskIds: [], projectIds: [], pdfIds: [], pageInputs: {}, includeTasks: false,
  });
});

it("uses only currently visible note attachments when the assistant settings open", async () => {
  setup();
  page.api.mockResolvedValue(history);
  let reads = 0;
  function asset(id: string, owner: string) {
    return { id, name: id + ".pdf", get noteId() { reads++; return owner; } };
  }
  const assets = [asset("a", "n"), asset("b", "other"), asset("c", "n")];
  Object.assign(page.data, { assets });
  try {
    await act(async () => root.render(<Chat />));
    await act(async () =>
      slot("textarea").onChange({ target: { value: "new text" } }),
    );
    expect(reads).toBe(0);
    const open = nodes.find((e) => e.props?.["aria-label"] === "问答设置");
    await act(async () => open.props.onClick());
    const sources = () =>
      slot(PdfSources).assets.map((a: { id: string }) => a.id);
    expect(reads).toBe(assets.length);
    expect(sources()).toEqual(["a", "c"]);
    page.data.notes = [{ id: "other", title: "second", section: "work" }];
    await act(async () => root.render(<Chat />));
    expect(sources()).toEqual(["b"]);
    Object.assign(page.data, { assets: [asset("d", "other"), ...assets] });
    await act(async () => root.render(<Chat />));
    expect(sources()).toEqual(["d", "b"]);
    expect(slot("textarea").value).toBe("new text");
  } finally {
    page.data.assets = [];
  }
});

it("retains source order, limits, and removal of unloaded choices", async () => {
  setup();
  const assets = Array.from({ length: 52 }, (_, i) => ({
    id: "a" + i, name: i === 1 ? "other.md" : i + ".PDF",
    noteId: "n", type: "application/pdf", size: 10, createdAt: "2026-01-01",
  }));
  const ids = assets.filter((a) => a.id !== "a1").slice(0, 50).map((a) => a.id);
  page.api.mockResolvedValue({
    items: ids.map((id) => ({
      asset_id: id, state: id === "a5" ? "pending" : "ready", coverage: {},
    })),
  });
  const onChange = vi.fn();
  const selected = ["a0", "a2", "a3", "a4"];
  function Preview() {
    nodes = walk(PdfSources({ assets, selected, disabled: false, onChange }));
    return null;
  }
  await act(async () => root.render(<Preview />));
  expect(page.api).toHaveBeenCalledWith("/ai/documents?asset_ids=" + ids.join(","));
  const inputs = () => nodes.filter((n) => n.type === "input").map((n) => n.props);
  expect(inputs()).toHaveLength(50);
  expect(inputs().slice(0, 6).map((i) => [i.checked, i.disabled])).toEqual([
    [true, false], [true, false], [true, false], [true, false],
    [false, true], [false, true],
  ]);
  inputs()[1].onChange({ target: { checked: false } });
  expect(onChange).toHaveBeenCalledWith(["a0", "a3", "a4"]);

  page.data.tasks = ids.slice(0, 6).map((id) => ({
    id, links: [{ note_id: id === "a4" ? "other" : "n", is_broken: id === "a3" }],
  }));
  nodes = walk(TaskSourcesPicker({ notes: new Set(["n"]), selected, onChange }));
  expect(inputs().map((i) => i.checked)).toEqual([true, true, false, false]);
  expect(inputs()[2].disabled).toBe(true);
  const remove = nodes.filter((n) => n.type === "button");
  expect(remove).toHaveLength(2);
  remove[1].props.onClick();
  expect(onChange).toHaveBeenLastCalledWith(["a0", "a2", "a3"]);
  const previous = ["a4", "a0", "a0"];
  nodes = walk(TaskSourcesPicker({ selected: previous, onChange }));
  inputs()[1].onChange({ target: { checked: true } });
  expect(onChange).toHaveBeenLastCalledWith(["a4", "a0", "a0", "a2"]);
  inputs()[0].onChange({ target: { checked: false } });
  expect(onChange).toHaveBeenLastCalledWith(["a4"]);
  expect(previous).toEqual(["a4", "a0", "a0"]);
});

it.each([
  ["?workflow=unknown", "local input", "s", "general"],
  ["?workflow=unknown&q=written", "written", "", "general"],
  ["?workflow=weekly&q=given", "given", "", "weekly"],
  ["?notes=n&task=t&task=t&project=p&account=a", "", "", "general"],
])("distinguishes assistant links from saved sessions for %s", async (search, question, id, workflow) => {
  setup();
  page.api.mockResolvedValue(history);
  vi.stubGlobal("location", { search });
  await act(async () => root.render(<Chat />));
  expect(slot("textarea").value).toBe(question);
  const view = JSON.parse(sessionStorage.getItem("gulunote.assistant.view")!);
  expect(view).toMatchObject({ question, id, workflow });
  if (search.includes("account")) {
    expect(localStorage.getItem("gulunote.provider")).toBe("a");
    expect(view).toMatchObject({
      scope: "objects", includeTasks: true, taskIds: ["t"],
      projectIds: ["p"], selected: ["n"],
    });
  }
});

it("keeps the current transcript across a page overlap and replaces refreshed entries once", async () => {
  await open();
  vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) => callback(0));
  const past = { ...turn, id: "past", created_at: "2025-12-01", question: "past" };
  page.api.mockResolvedValueOnce({
    items: [past, { ...turn, question: "older copy" }], next_before: null,
  });
  await act(async () => older().onClick());
  const prompts = () => messages().entries.map((e: any) => e.question);
  expect(prompts()).toEqual(["past", "original"]);
  page.api.mockResolvedValueOnce({
    items: [
      { ...turn, id: "two", question: "next", created_at: "2026-01-02" },
      { ...turn, question: "fresh copy" },
    ],
    next_before: null,
  });
  await focus();
  expect(prompts()).toEqual(["past", "fresh copy", "next"]);
});

it("stops the first outstanding reply in a restored transcript and keeps the rest", async () => {
  setup();
  const items = [
    { ...turn, id: "first", state: "queued" },
    { ...turn, id: "second", state: "generating" },
    turn,
  ];
  page.api.mockResolvedValue({ items, next_before: null });
  page.write.mockReset().mockResolvedValueOnce({});
  await act(async () => root.render(<Chat />));
  const stop = () => nodes.find((e) => e.props?.children === "停止回答");
  await act(async () => stop().props.onClick(new Event("click")));
  expect(page.write).toHaveBeenCalledExactlyOnceWith("/ai/requests/first/cancel");
  expect(messages().entries.map((e: any) => e.status)).toEqual([
    "cancelled", "generating", "completed",
  ]);
  expect(stop()).toBeDefined();
});

it("prevents a stop click from submitting the restored question again", async () => {
  await open();
  page.ask.mockReset().mockImplementation(
    (_text, _scope, _data, signal) => new Promise((_, reject) => {
      signal.addEventListener("abort", () => reject(new DOMException("stop", "AbortError")));
    }),
  );
  await act(async () => {
    void messages().submit();
  });
  const click = new Event("click", { cancelable: true });
  await act(async () => {
    nodes.find((e) => e.props?.children === "停止回答").props.onClick(click);
  });
  expect(click.defaultPrevented).toBe(true);
  expect(slot("textarea").value).toBe("local input");
  expect(messages().entries.at(-1).status).toBe("cancelled");
  expect(page.ask).toHaveBeenCalledTimes(1);
});

it("does not submit an old question from controls rendered for another library", async () => {
  await open();
  page.ask.mockReset().mockResolvedValue({ text: "stale" });
  page.scope = "other.epoch.1";
  await act(async () => messages().submit("old input"));
  expect(page.ask).not.toHaveBeenCalled();
  expect(slot("textarea").value).toBe("local input");
});

it.each(["start", "done", "failure"])(
  "ignores stale stop %s across a change of access",
  async (phase) => {
    setup();
    page.api.mockResolvedValue({ items: [{ ...turn, state: "queued" }], next_before: null });
    let finish!: () => void;
    page.write.mockReset().mockImplementation(() =>
      new Promise((resolve, reject) => {
        finish = () => phase === "failure" ? reject(Error("stale stop")) : resolve({});
      }),
    );
    await act(async () => root.render(<Chat />));
    page.api.mockReturnValue(new Promise(() => {}));
    if (phase === "start") page.scope = "lib.epoch.2";
    await act(async () => {
      nodes.find((e) => e.props?.children === "停止回答").props.onClick(new Event("click"));
    });
    if (phase === "start") {
      expect(page.write).not.toHaveBeenCalled();
      return;
    }
    expect(page.write).toHaveBeenCalledExactlyOnceWith("/ai/requests/one/cancel");
    page.scope = "lib.epoch.2";
    await act(async () => finish());
    expect(messages().entries[0].status).toBe("queued");
    expect(nodes.some((e) => e.props?.message === "stale stop")).toBe(false);
  },
);

it.each(["denied", "empty"])(
  "masks the current transcript and open source on %s while keeping local input",
  async (reason) => {
    await open();
    page.ask.mockRejectedValueOnce(Error("pending"));
    await act(async () => messages().submit("pending"));
    expect(messages().entries.some((e: any) => e.question === "pending")).toBe(
      true,
    );
    const answer = messages().entries.find((e: any) => e.answer).answer;
    await act(async () => messages().setEvidence(answer.evidence[0]));
    expect(nodes).toContain("private quote");
    for (const response of [
      { items: [] },
      { items: [], next_before: "older" },
      {
        items: [{ ...turn, session_id: "other", evidence: [] }],
        next_before: null,
      },
    ]) {
      page.api.mockResolvedValueOnce(response);
      await focus();
      expect(nodes).toContain("private quote");
    }
    page.api.mockRejectedValueOnce(network);
    await focus();
    expect(nodes).toContain("private quote");
    let finish!: (v: unknown) => void;
    page.api.mockReturnValueOnce(
      new Promise((resolve) => {
        finish = resolve;
      }),
    );
    await focus();
    if (reason === "denied") page.api.mockRejectedValueOnce(denial);
    else page.api.mockResolvedValueOnce({ items: [], next_before: null });
    await focus();
    await act(async () => finish(history));
    expect(nodes).not.toContain("private quote");
    expect(messages().entries.map((e: any) => e.question)).toEqual(["pending"]);
    expect(slot("textarea").value).toBe("local input");
  },
);

it("ignores a missing page and drops late older entries after a complete empty first page", async () => {
  await open();
  page.api.mockRejectedValueOnce(
    Object.assign(Error("cursor"), { status: 404 }),
  );
  await act(async () => older().onClick());
  expect(messages().entries).toHaveLength(1);
  let release!: (v: unknown) => void;
  page.api.mockReturnValueOnce(
    new Promise((resolve) => {
      release = resolve;
    }),
  );
  await act(async () => older().onClick());
  page.api.mockResolvedValueOnce({ items: [], next_before: null });
  await focus();
  await act(async () =>
    release({ items: [{ ...turn, id: "old" }], next_before: null }),
  );
  expect(messages().entries).toEqual([]);
});

it("keeps the matched collection scope on the draft only", async () => {
  await open(false);
  const saved = {
    ...card,
    payload: { scope_ref: { collection: "c" } },
    scope_json: { kind: "selected_notes", note_ids: ["previous"] },
  };
  page.api.mockResolvedValueOnce({ items: [{ id: "c", filters_json: { tag: "new" } }] });
  page.write.mockReset().mockResolvedValue({ note_ids: ["current"] });
  await act(async () => slot(KnowledgeCardView).onRegenerate(saved));
  expect(slot(ProjectCard).scope).toEqual({
    kind: "selected_notes", note_ids: ["current"], collection_id: "c",
  });
  expect(saved.scope_json.note_ids).toEqual(["previous"]);
});

it.each([false, true])("keeps a newer project draft when a previous save completes (reopened %s)", async (reopen) => {
  await open(false);
  const first = { ...card, scope_json: { folder_id: "a" } };
  const second = { ...card, id: "second", scope_json: { folder_id: "b" } };
  const select = (value: typeof first) =>
    act(async () => slot(KnowledgeCardView).onRegenerate(value));
  await select(first);
  const finish = slot(ProjectCard).onSaved;
  await select(second);
  if (reopen) await select(first);
  const active = slot(ProjectCard);
  await act(async () => finish());
  expect(page.api).toHaveBeenCalledTimes(2);
  expect(slot(ProjectCard)?.card.id).toBe(active.card.id);
  expect(slot(ProjectCard)?.scope).toEqual(active.card.scope_json);
  await act(async () => active.onSaved());
  expect(page.api).toHaveBeenCalledTimes(3);
  expect(slot(ProjectCard)).toBeUndefined();
});

it.each(["session", "tab", "denial", "second card", "unmount"])(
  "never previews an old collection after a change of %s",
  async (reason) => {
    await open(false);
    page.write.mockReset().mockResolvedValue({ note_ids: ["n"] });
    const old = holdRead();
    const { onRegenerate } = slot(KnowledgeCardView);
    await act(async () => {
      onRegenerate({ ...card, payload: { scope_ref: { collection: "old" } } });
    });
    expect(page.api).toHaveBeenLastCalledWith("/ai/collections");
    if (reason === "session") {
      const fresh = holdRead();
      page.epoch = "second";
      page.scope = "lib.second.1";
      await act(async () => page.listeners.forEach((notify) => notify()));
      expect.soft(slot(KnowledgeCardView)).toBeUndefined();
      await act(async () => fresh.resolve({
        items: [{ ...card, id: "new library" }],
        next_offset: null,
      }));
      expect.soft(slot(KnowledgeCardView)?.card.id).toBe("new library");
    } else if (reason === "tab") {
      page.tab = "review";
      await act(async () => root.render(<Library />));
    } else if (reason === "denial") {
      page.api.mockRejectedValueOnce(denial);
      await focus();
    } else if (reason === "second card") {
      await act(async () => {
        onRegenerate({ ...card, id: "second", scope_json: { kind: "all" } });
      });
    } else await act(async () => root.render(null));
    await act(async () => old.resolve({ items: [{ id: "old", filters_json: { tag: "private" } }] }));
    expect.soft(page.write).not.toHaveBeenCalled();
    expect(slot(ProjectCard)?.card?.id).toBe(reason === "second card" ? "second" : undefined);
  },
);

it("never revives a denied project when a preview finishes late", async () => {
  await open(false);
  let finish!: (value: unknown) => void;
  page.api.mockResolvedValueOnce({ items: [{ id: "old", filters_json: {} }] });
  page.write.mockReset().mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
  await act(async () => {
    slot(KnowledgeCardView).onRegenerate({ ...card, payload: { scope_ref: { collection: "old" } } });
  });
  expect(page.write).toHaveBeenCalledTimes(1);
  page.api.mockRejectedValueOnce(denial);
  await focus();
  await act(async () => finish({ note_ids: ["n"] }));
  expect(slot(ProjectCard)).toBeUndefined();
});

it.each(["library", "epoch"] as const)(
  "clears the previous provider while waiting for another %s and ignores late choices",
  async (field) => {
    setup();
    const onSelect = vi.fn();
    function Choice() {
      nodes = walk(ProviderChoice({ onSelect, needsAgent: false }));
      return null;
    }
    const before = { id: "old", kind: "mock", display_name: "private" };
    const after = { id: "new", kind: "mock", display_name: "current" };
    page.api.mockResolvedValue({ items: [before] });
    await act(async () => root.render(<Choice />));
    expect(onSelect).toHaveBeenLastCalledWith(before);
    const late = holdRead();
    await focus();
    const fresh = holdRead();
    page[field] = "second";
    page.scope = page.library + "." + page.epoch + ".1";
    await act(async () => page.listeners.forEach((notify) => notify()));
    expect.soft(onSelect).toHaveBeenLastCalledWith(undefined);
    expect.soft(slot("select").value).toBe("");
    expect.soft(nodes.join(" ")).not.toContain("private");
    await act(async () => fresh.resolve({ items: [after] }));
    await act(async () => late.resolve({ items: [before] }));
    expect.soft(slot("select").value).toBe(after.id);
    expect.soft(onSelect).toHaveBeenLastCalledWith(after);
    expect(localStorage.getItem("gulunote.provider")).toBe(after.id);
  },
);

it.each(["library", "unmount", "new topic", "current"])(
  "previews an assistant collection only in its requesting view (%s)",
  async (reason) => {
    setup();
    sessionStorage.setItem("gulunote.assistant.view", JSON.stringify({
      collectionId: "c", scope: "all",
    }));
    page.write.mockReset().mockResolvedValue({ note_ids: ["n"] });
    const old = holdRead();
    await act(async () => root.render(<Chat />));
    expect(page.api).toHaveBeenCalledWith("/ai/collections");
    if (reason === "library") {
      page.library = "changed";
      page.scope = "changed.epoch.1";
    } else if (reason === "unmount") await act(async () => root.render(null));
    else if (reason === "new topic") {
      const button = nodes.find((x) => x.props?.["aria-label"] === "新对话");
      await act(async () => button.props.onClick());
    }
    await act(async () => old.resolve({ items: [{ id: "c", filters_json: { tag: "original" } }] }));
    if (reason === "current") {
      expect(page.write).toHaveBeenCalledWith("/ai/collections/preview", { filters: { tag: "original" } });
      expect(JSON.parse(sessionStorage.getItem("gulunote.assistant.view")!).selected).toEqual(["n"]);
    } else expect(page.write).not.toHaveBeenCalled();
  },
);

function Panel(props: Parameters<typeof SmartCollections>[0]) {
  nodes = walk(SmartCollections(props));
  return null;
}
function Browse() {
  const view = walk(Knowledge()).find((x) => x.type === SmartCollections);
  return <Panel key={view.key} {...view.props} />;
}

it.each(["library", "epoch"] as const)(
  "never previews another %s's collection and restores unsaved filters on return",
  async (field) => {
    setup();
    page.tab = "collections&collection=c";
    page.write.mockReset().mockResolvedValue({ items: [], note_ids: [] });
    const fieldNode = (label: string) => nodes.find((n) => n.props?.["aria-label"] === label)?.props;
    const edit = () => nodes.find((n) =>
      n.type === "button" && n.props.children.includes("编辑条件"),
    );
    const change = async (value: string) => {
      page[field] = value;
      page.scope = page.library + "." + page.epoch + ".1";
      await act(async () => page.listeners.forEach((notify) => notify()));
    };
    const items = (name: string) => ({
      items: [{ id: "c", revision: "3", name, filters_json: { tag: name } }],
    });
    const old = holdRead();
    await act(async () => root.render(<Browse />));
    expect(page.api).toHaveBeenCalledWith("/ai/collections");
    page.api.mockResolvedValue(items("new"));
    const origin = page[field];
    await change("second");
    await act(async () => old.resolve(items("private")));
    expect(page.write.mock.calls.map(([, body]) => body.filters.tag)).toEqual(["new"]);
    await act(async () => edit().props.onClick());
    await act(async () => {
      fieldNode("合集名称").onChange({ target: { value: "unsaved name" } });
      fieldNode("合集标签").onChange({ target: { value: "unsaved tag" } });
    });
    page.api.mockResolvedValue(items("private"));
    await change(origin);
    expect(fieldNode("合集名称")).toBeUndefined();
    expect(slot("h2").children).toBe("private");
    page.api.mockResolvedValue(items("new"));
    await change("second");
    expect(fieldNode("合集名称").value).toBe("unsaved name");
    expect(fieldNode("合集标签").value).toBe("unsaved tag");
    expect(page.write).toHaveBeenCalledTimes(2);
  },
);

it("limits collection rows to the visible page and supplies every id when a project opens", async () => {
  setup();
  page.tab = "collections&collection=c";
  const selected = { id: "c", revision: "3", name: "initial", filters_json: { tag: "tag" } };
  let hiddenReads = 0;
  const items = Array.from({ length: 70 }, (_, i) => ({
    get id() {
      if (i >= 50) hiddenReads++;
      return "n" + i;
    },
    title: "match",
    updated_at: "2026-02-10T12:00:00Z",
  }));
  page.api.mockResolvedValue({ items: [selected] });
  page.write.mockReset().mockResolvedValue({ items });
  const click = (text: string) => act(async () => {
    const action = nodes.find((e) => e.type === "button" && e.props.children.includes(text));
    action.props.onClick();
  });
  const field = (label: string) => nodes.find((n) => n.props?.["aria-label"] === label).props;
  const editName = (value: string) =>
    act(async () => field("合集名称").onChange({ target: { value } }));
  await act(async () => root.render(<Browse />));
  await click("编辑条件");
  await editName("  renamed  ");
  expect.soft(hiddenReads).toBe(0);
  page.write.mockResolvedValueOnce({ revision: "4" });
  await click("保存合集");
  expect(slot("h2").children).toBe("renamed");
  await click("编辑条件");
  await editName("ignore");
  await click("取消");
  expect(slot("h2").children).toBe("renamed");
  expect.soft(hiddenReads).toBe(0);
  await click("创建项目接续卡");
  expect(slot(ProjectCard).scope.note_ids).toEqual(items.map((r) => r.id));
  expect(selected.name).toBe("initial");
});

it("waits for the current library snapshot before offering collection folders", async () => {
  setup();
  page.tab = "collections&collection=c";
  const previous = page.data.preferences;
  page.data.preferences = { settingsScope: "old.library" };
  page.write.mockReset().mockResolvedValue({ items: [], note_ids: [] });
  page.api.mockResolvedValue({
    items: [{ id: "c", revision: "1", name: "active", filters_json: {} }],
  });
  try {
    await act(async () => root.render(<Browse />));
    expect(slot("h2")).toBeUndefined();
    page.data.preferences = { settingsScope: "lib.epoch" };
    await act(async () => root.render(<Browse />));
    expect(slot("h2").children).toBe("active");
  } finally {
    page.data.preferences = previous;
  }
});

it("does not redisplay cards from cache or a delayed response after explicit denial", async () => {
  await open(false);
  expect(slot(KnowledgeCardView).card.sources[0].excerpt).toBe("private quote");
  page.api.mockRejectedValueOnce(network);
  await focus();
  expect(slot(KnowledgeCardView).offline).toBe(true);
  let finish!: (v: unknown) => void;
  page.api.mockReturnValueOnce(
    new Promise((resolve) => {
      finish = resolve;
    }),
  );
  await focus();
  page.api.mockRejectedValueOnce(denial);
  await focus();
  await act(async () => finish(cards));
  page.api.mockRejectedValueOnce(network);
  await focus();
  expect(slot(KnowledgeCardView)).toBeUndefined();
  await focus();
  expect(slot(KnowledgeCardView).card.id).toBe("one");
});

it("ignores a late denial from a superseded read and hides an unavailable quote by request ID", async () => {
  await open();
  const quote = messages().entries[0].answer.evidence[0];
  await act(async () => messages().setEvidence(quote));
  let fail!: (value: unknown) => void;
  page.api.mockReturnValueOnce(
    new Promise((_, reject) => {
      fail = reject;
    }),
  );
  await focus();
  await focus();
  await act(async () => fail(denial));
  expect(nodes).toContain("private quote");
  page.api.mockResolvedValueOnce({
    items: [
      {
        ...turn,
        evidence: [{ ...turn.evidence[0], excerpt: "", state: "unavailable" }],
      },
    ],
    next_before: null,
  });
  await focus();
  expect(nodes).not.toContain("private quote");
  expect(messages().entries[0].answer.text).toBe("answer");
});

function holdRead() {
  let resolve!: (v: unknown) => void;
  let reject!: (e: Error) => void;
  page.api.mockReturnValueOnce(
    new Promise((yes, no) => {
      resolve = yes;
      reject = no;
    }),
  );
  return { resolve, reject };
}

it.each(["first", "older"])(
  "invalidates an outstanding %s read when the other route loses access",
  async (late) => {
    await open();
    page.ask.mockRejectedValueOnce(Error("pending"));
    await act(async () => messages().submit("pending"));
    const draft = messages().entries.find((e: any) => e.question === "pending");
    expect(draft.id).toMatch(/^draft-/);
    const quote = messages().entries.find((e: any) => e.answer).answer
      .evidence[0];
    await act(async () => messages().setEvidence(quote));
    const paginate = () => act(async () => older().onClick());
    const held = holdRead();
    if (late === "first") await focus();
    else await paginate();
    expect(nodes).toContain("private quote");
    page.api.mockRejectedValueOnce(denial);
    if (late === "first") await paginate();
    else await focus();
    expect(messages().entries).toEqual([draft]);
    expect(nodes).not.toContain("private quote");
    await act(async () => held.resolve(history));
    expect(messages().entries).toEqual([draft]);
    expect(nodes).not.toContain("private quote");
    expect(slot("textarea").value).toBe("local input");
    await focus();
    expect(messages().entries).toContainEqual(draft);
    expect(messages().entries.some((e: any) => e.id === "one")).toBe(true);
  },
);

it("keeps a readable conversation pageable while the previous page is pending", async () => {
  await open();
  vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) =>
    callback(0),
  );
  const old = holdRead();
  await act(async () => older().onClick());
  await act(async () =>
    nodes
      .find((e) => e.props?.["aria-label"] === "展开对话列表")
      .props.onClick(),
  );
  page.api
    .mockResolvedValueOnce({ items: [] })
    .mockResolvedValueOnce({ items: [] })
    .mockResolvedValueOnce({
      items: [{ ...turn, id: "two", session_id: "other" }],
      next_before: "two",
    });
  await act(async () =>
    slot(Conversations).onSelect({ id: "other", scope: { kind: "all" } }),
  );
  expect(older().disabled).toBe(false);
  const next = holdRead();
  await act(async () => older().onClick());
  await act(async () => old.reject(denial));
  expect(older().disabled).toBe(true);
  expect(messages().entries.map((e: any) => e.id)).toEqual(["two"]);
  await act(async () => next.resolve({ items: [], next_before: null }));
  expect(messages().entries.map((e: any) => e.id)).toEqual(["two"]);
  expect(
    nodes.some((e) => e.props?.className === "text-button older-messages"),
  ).toBe(false);
  expect(slot("textarea").value).toBe("local input");
});

it("evicts only the denied card list across offline remounts until a fresh authorized read", async () => {
  await open(false);
  const key = "gulunote.cards.epoch.project.true";
  const other = [
    "gulunote.cards.epoch.study.true",
    "gulunote.cards.else.project.true",
  ];
  for (const k of other)
    localStorage.setItem(k, JSON.stringify([{ ...card, id: "other" }]));
  const offlineMount = async (id: string) => {
    page.api.mockRejectedValueOnce(network);
    await act(async () => root.render(<Library key={id} />));
  };
  await offlineMount("before");
  expect(slot(KnowledgeCardView).card.sources[0].excerpt).toBe("private quote");
  page.api.mockRejectedValueOnce(denial);
  await focus();
  expect(slot(KnowledgeCardView)).toBeUndefined();
  await offlineMount("after");
  expect.soft(slot(KnowledgeCardView)).toBeUndefined();
  expect.soft(localStorage.getItem(key) || "").not.toContain("private quote");
  for (const k of other) expect(localStorage.getItem(k)).toContain("other");
  const stale = holdRead();
  await focus();
  page.scope = "lib.epoch.2";
  await act(async () => stale.resolve(cards));
  expect(slot(KnowledgeCardView)).toBeUndefined();
  page.api.mockResolvedValueOnce({
    items: [
      { ...card, sources: [{ ...card.sources[0], excerpt: "current quote" }] },
    ],
    next_offset: null,
  });
  await act(async () => root.render(<Library key="authorized" />));
  expect(slot(KnowledgeCardView).card.id).toBe(card.id);
  await offlineMount("again");
  expect(slot(KnowledgeCardView).card.sources[0].excerpt).toBe("current quote");
});

it.each(["completed", "no receipt"])(
  "keeps the second conversation active after a delayed first request (%s)",
  async (outcome) => {
    await open();
    let finish!: () => void;
    page.ask.mockImplementationOnce(
      (_q, _scope, _data, _signal, progress) =>
        new Promise((resolve, reject) => {
          finish = () => {
            if (outcome === "no receipt") return reject(network);
            progress({ id: "late", session_id: "s", state: "completed" });
            resolve({ requestId: "late", sessionId: "s", answer: "late" });
          };
        }),
    );
    await act(async () => {
      void messages().submit("first question");
    });
    const firstSignal = page.ask.mock.calls.at(-1)![3];
    await act(async () =>
      nodes
        .find((e) => e.props?.["aria-label"] === "展开对话列表")
        .props.onClick(),
    );
    page.api.mockImplementation(async (path: string) =>
      path.includes("/ai/history")
        ? {
            items: [{ ...turn, id: "two", session_id: "other" }],
            next_before: null,
          }
        : { items: [] },
    );
    await act(async () =>
      slot(Conversations).onSelect({ id: "other", scope: { kind: "all" } }),
    );
    expect(firstSignal.aborted).toBe(false);
    expect(messages().entries.map((e: any) => e.id)).toEqual(["two"]);
    let stop!: () => void;
    page.ask.mockReturnValueOnce(
      new Promise((_, reject) => {
        stop = () => reject(network);
      }),
    );
    await act(async () => {
      void messages().submit("second question");
    });
    const active = messages().busy;
    expect(active).toBeTruthy();
    expect(page.ask.mock.calls.at(-1)![6]).toBe("other");
    await act(async () => finish());
    expect(messages().busy).toBe(active);
    expect(slot(Conversations).current).toBe("other");
    expect(slot("textarea").value).toBe("local input");
    expect(messages().entries.map((e: any) => e.id)).toEqual(["two", active]);
    expect(nodes.includes("找回原问题")).toBe(outcome === "no receipt");
    await act(async () => stop());
  },
);

it("preserves the in-flight draft and current input when paging is denied", async () => {
  await open();
  const old = holdRead();
  await act(async () => older().onClick());
  let fail!: (e: Error) => void;
  page.ask.mockReturnValueOnce(
    new Promise((_, reject) => {
      fail = reject;
    }),
  );
  await act(async () => {
    void messages().submit("in flight");
  });
  const draft = messages().entries.find((e: any) => e.id === messages().busy);
  expect(draft.question).toBe("in flight");
  await act(async () =>
    old.reject(Object.assign(Error("denied"), { status: 401 })),
  );
  expect(messages().entries).toEqual([draft]);
  expect(messages().busy).toBe(draft.id);
  page.api.mockRejectedValueOnce(network);
  await act(async () => fail(network));
  expect(messages().entries).toMatchObject([
    { id: draft.id, status: "failed" },
  ]);
  expect(slot("textarea").value).toBe("local input");
});

function cardLists(missing = false) {
  const items = ["project", "study"].flatMap((kind) =>
    ["a", "b"].map((suffix) => {
      const hidden = missing && suffix === "a";
      const id = kind + suffix,
        excerpt = hidden ? "" : "task quote " + suffix;
      return {
        id,
        kind,
        request_id: "request-" + id,
        revision: "1",
        title: "same",
        body: excerpt,
        payload: hidden ? {} : { answer: excerpt, quote: excerpt },
        tasks: [],
        state: hidden ? "missing" : "current",
        sources: [
          {
            id: suffix,
            note_id: suffix,
            kind: "note",
            status: "current",
            excerpt: "note " + suffix,
          },
          {
            id: "t" + suffix,
            note_id: null,
            kind: "task",
            status: hidden ? "missing" : "current",
            excerpt,
            current_excerpt: excerpt,
            content_hash: "hash",
            source_revision: 1,
          },
        ],
      };
    }),
  );
  const list = (kind?: string) => ({
    items: items.filter((c) => !kind || c.kind === kind),
    next_offset: null,
  });
  return {
    due: list("study"),
    all: list("study"),
    project: list("project"),
    review: list(),
  };
}
const samples = [
  {
    epoch: "epoch",
    lid: "lib",
    notes: ["a", "b"],
    tasks: ["ta", "tb"],
    before: cardLists(),
    missing: cardLists(true),
    restored: cardLists(),
  },
];
const paths = {
  due: "kind=study&due=true",
  all: "kind=study&due=false",
  project: "kind=project&due=false",
  review: "include_summary=true&due=false",
};
const rendered = new Map<string, any[]>();
function InspectCard(props: Parameters<typeof KnowledgeCardView>[0]) {
  const view = walk(KnowledgeCardView(props));
  const details = view.filter((n) => n.type === SourceDetails);
  rendered.set(props.card.id, [
    ...view,
    ...details.flatMap((n) => walk(SourceDetails(n.props))),
  ]);
  return null;
}
function InspectPage() {
  nodes = walk(Knowledge());
  rendered.clear();
  return nodes
    .filter((n) => n.type === KnowledgeCardView)
    .map((n) => (
      <InspectCard
        key={n.props.card.id}
        card={n.props.card}
        offline={n.props.offline}
        onRefresh={n.props.onRefresh}
        onRegenerate={n.props.onRegenerate}
      />
    ));
}
for (const sample of samples)
  it.each([
    ["review", "project"],
    ["review", "due"],
    ["due", "all"],
    ["all", "due"],
    ["project", "project"],
    ["due", "due"],
    ["review", "project", "blocked"],
    ["review", "due", "blocked"],
    ["due", "all", "blocked"],
    ["all", "due", "blocked"],
    ["due", "due", "blocked"],
  ] as const)(
    "keeps confirmed missing sources hidden from %s to offline %s (%#)",
    async (online, offline, blocked?: "blocked") => {
      setup();
      page.epoch = sample.epoch;
      page.scope = sample.lid + "." + sample.epoch;
      page.data.notes = sample.notes.map((id) => ({
        id,
        title: "same",
        section: "work",
      }));
      page.data.tasks = sample.tasks.map((id) => ({ id }));
      const { api } =
        await vi.importActual<typeof import("../src/data/session")>(
          "../src/data/session",
        );
      page.api.mockImplementation(api);
      let phase:
        | keyof Pick<typeof sample, "before" | "missing" | "restored">
        | "offline" = "before";
      const fetch = vi.fn(async (url: string) => {
        const filter = (Object.keys(paths) as (keyof typeof paths)[]).find(
          (k) => url === "/api/v1/ai/cards?" + paths[k] + "&offset=0",
        );
        if (!filter) throw Error(url);
        if (phase === "offline") throw TypeError("offline");
        return Response.json({ data: sample[phase][filter] });
      });
      vi.stubGlobal("fetch", fetch);
      let mount = 0;
      const show = async (filter: keyof typeof paths) => {
        page.tab = filter === "due" || filter === "all" ? "study" : filter;
        await act(async () => root.render(<InspectPage key={++mount} />));
        if (filter === "all") {
          const box = nodes.find((n) => n.props?.type === "checkbox");
          await act(async () =>
            box.props.onChange({ target: { checked: false } }),
          );
        }
        expect(fetch.mock.calls.at(-1)?.[0]).toBe(
          "/api/v1/ai/cards?" + paths[filter] + "&offset=0",
        );
      };
      const visible = () => [...rendered.values()].flat();
      const projection = (s: any) => [
        s.kind,
        s.id,
        s.status,
        s.excerpt,
        s.current_excerpt,
      ];
      const key = (filter: keyof typeof paths) =>
        "gulunote.cards." +
        page.epoch +
        "." +
        {
          due: "study.true",
          all: "study.false",
          project: "project.true",
          review: "review.true",
        }[filter];
      await show(offline);
      expect(visible().join(" ")).toContain("task quote a");
      await show(online);
      const write =
        blocked &&
        vi.spyOn(localStorage, "setItem").mockImplementation(() => {
          throw Error("read only");
        });
      const old = holdRead();
      await focus();
      phase = "missing";
      await focus();
      await act(async () => old.resolve(sample.before[online]));
      expect(visible()).toContain("来源当前不可用，旧摘录已隐藏。");
      if (online === "review") expect(rendered.size).toBe(2);
      const closed = holdRead();
      await focus();
      phase = "offline";
      await show(offline);
      await act(async () => closed.resolve(sample.before[online]));
      expect.soft(visible().join(" ")).not.toContain("task quote a");
      expect.soft(visible()).toContain("来源当前不可用，旧摘录已隐藏。");
      expect(visible()).toEqual(expect.arrayContaining(["note a", "note b"]));
      expect(visible().join(" ")).toContain("task quote b");
      for (const node of nodes.filter((n) => n.type === KnowledgeCardView)) {
        const c = node.props.card;
        const live = sample.missing[offline].items.find((x) => x.id === c.id)!;
        expect
          .soft(c.sources.map(projection))
          .toEqual(live.sources.map(projection));
        expect.soft(c.body).toBe(live.body);
        expect.soft(c.state).toBe(live.state);
      }
      for (const filter of [online, offline]) {
        const saved = localStorage.getItem(key(filter))!;
        if (write) {
          expect(saved).toContain("task quote a");
          continue;
        }
        expect.soft(saved).not.toContain("task quote a");
        for (const c of JSON.parse(saved)) {
          const live = sample.missing[filter].items.find((x) => x.id === c.id)!;
          expect
            .soft(c.sources.map(projection))
            .toEqual(live.sources.map(projection));
          expect.soft(c.state).toBe(live.state);
          expect.soft(c.tasks).toEqual(live.tasks);
        }
      }
      if (write) {
        phase = "restored";
        await focus();
        expect(visible().join(" ")).toContain("task quote a");
        phase = "offline";
        await show(offline);
        expect.soft(visible().join(" ")).not.toContain("task quote a");
        write.mockRestore();
      }
      phase = "restored";
      await focus();
      phase = "offline";
      await show(offline);
      expect(visible().join(" ")).toContain("task quote a");
    },
  );

it("keeps local inputs and a pending save while hiding an unedited answer on source loss", async () => {
  setup();
  page.tab = "study";
  const first = cardLists().due;
  page.api.mockResolvedValue(first);
  await act(async () => root.render(<InspectPage />));
  const view = () => rendered.get(first.items[0].id)!;
  const button = (text: string) =>
    view().find((n) => n.type === "button" && n.props.children === text).props;
  const notes = () =>
    view().find((n) => n.type === "textarea" && n.props["aria-label"]).props;
  const answer = () =>
    view().find((n) => n.type === "textarea" && !n.props["aria-label"]).props;
  const question = () => view().find((n) => n.type === "input").props;
  await act(async () => button("编辑卡片").onClick());
  expect(answer().value).toBe("task quote a");
  await act(async () => {
    notes().onChange({ target: { value: "local note" } });
    question().onChange({ target: { value: "local question" } });
  });
  let fail!: (e: Error) => void;
  page.write.mockReset().mockReturnValueOnce(
    new Promise((_, reject) => {
      fail = reject;
    }),
  );
  await act(async () => button("保存备注").onClick());
  page.api.mockResolvedValue(cardLists(true).due);
  page.data = { ...page.data };
  await act(async () => root.render(<InspectPage />));
  expect(notes().value).toBe("local note");
  expect(notes().disabled).toBe(true);
  expect(question().value).toBe("local question");
  expect(answer().value).toBe("");
  await act(async () => fail(network));
  expect(notes().disabled).toBe(false);
  expect(notes().value).toBe("local note");
  expect(page.write).toHaveBeenCalledTimes(1);
});

it("does not treat an incomplete list or another request, source or epoch as revocation", async () => {
  setup();
  page.tab = "review";
  const original = cardLists().due.items[0];
  const key = "gulunote.cards.epoch.study.false";
  const other = "gulunote.cards.other.study.false";
  const task = original.sources[1];
  const rows = [
    original,
    { ...original, id: "other" },
    { ...original, request_id: "other" },
    ...[
      { id: "other" },
      { note_id: "other" },
      { kind: "pdf" },
      { source_revision: 2 },
      { content_hash: "other" },
    ].map((fields) => ({ ...original, sources: [{ ...task, ...fields }] })),
  ];
  localStorage.setItem(key, JSON.stringify(rows));
  localStorage.setItem(other, JSON.stringify([original]));
  page.api
    .mockResolvedValueOnce({ items: [], next_offset: 1 })
    .mockResolvedValueOnce({
      items: [cardLists().due.items[1]],
      next_offset: 1,
    });
  await act(async () => root.render(<InspectPage />));
  await focus();
  expect(JSON.parse(localStorage.getItem(key)!)).toEqual(rows);
  page.api.mockResolvedValueOnce(cardLists(true).review);
  await focus();
  const [masked, ...remaining] = JSON.parse(localStorage.getItem(key)!);
  expect(masked.sources[1].status).toBe("missing");
  expect(remaining).toEqual(rows.slice(1));
  expect(JSON.parse(localStorage.getItem(other)!)).toEqual([original]);
});

it.each([401, 403])(
  "blocks a %s list despite failed deletion until fresh data is persisted",
  async (status) => {
    await open(false);
    const key = "gulunote.cards.epoch.project.true";
    const other = "gulunote.cards.epoch.study.true";
    localStorage.setItem(other, JSON.stringify([card]));
    vi.spyOn(localStorage, "removeItem").mockImplementation(() => {
      throw Error("read only");
    });
    page.api.mockRejectedValueOnce(Object.assign(Error("denied"), { status }));
    await focus();
    expect(localStorage.getItem(key)).toContain("private quote");
    const remount = async (id: string) => {
      page.api.mockRejectedValueOnce(network);
      await act(async () => root.render(<Library key={id} />));
    };
    await remount("denied");
    expect.soft(slot(KnowledgeCardView)).toBeUndefined();
    page.tab = "study";
    await remount("allowed");
    expect(slot(KnowledgeCardView).card.id).toBe(card.id);
    page.tab = "project";
    await remount("back");
    const write = vi.spyOn(localStorage, "setItem").mockImplementation(() => {
      throw Error("read only");
    });
    const current = {
      items: [
        {
          ...card,
          body: "fresh",
          sources: [{ ...card.sources[0], excerpt: "fresh" }],
        },
      ],
      next_offset: null,
    };
    page.api.mockResolvedValueOnce(current);
    await focus();
    expect(slot(KnowledgeCardView).card.body).toBe("fresh");
    await remount("write failed");
    expect.soft(slot(KnowledgeCardView)).toBeUndefined();
    write.mockRestore();
    page.api.mockResolvedValueOnce(current);
    await focus();
    await remount("saved");
    expect(slot(KnowledgeCardView).card.sources[0].excerpt).toBe("fresh");
  },
);

it.each([false, true])(
  "masks only the matching project version without borrowing the current request (single=%s)",
  async (single) => {
    setup();
    page.data.notes = ["a", "c"].map((id) => ({
      id,
      title: "same",
      section: "work",
    }));
    page.data.tasks = [{ id: "ta" }];
    const old = cardLists().project.items[0],
      lost = cardLists(true).project.items[0];
    const first = {
      revision: "1",
      updated_at: "2026-01-01",
      body: "version one",
      sources: [
        ...old.sources,
        { ...old.sources[0], id: "c", note_id: "c", excerpt: "note c" },
      ],
    };
    const target = {
      revision: single ? "1" : "2",
      updated_at: "2026-01-02",
      body: "target body",
      sources: old.sources,
    };
    const history = single ? [target] : [target, first];
    const cached = { ...old, revision: single ? "3" : "4", history };
    const current = {
      ...cached,
      ...lost,
      revision: cached.revision,
      history: [
        { ...target, body: "", sources: lost.sources },
        ...history.slice(1),
      ],
    };
    const key = "gulunote.cards.epoch.project.true";
    page.api.mockResolvedValueOnce({ items: [cached], next_offset: null });
    await act(async () => root.render(<InspectPage />));
    page.tab = "review";
    page.api.mockResolvedValueOnce({ items: [current], next_offset: null });
    await act(async () => root.render(<InspectPage key="review" />));
    const [saved] = JSON.parse(localStorage.getItem(key)!);
    expect(saved.history[0].body).toBe("");
    expect(saved.history[0].sources[1]).toMatchObject({
      status: "missing",
      excerpt: "",
      current_excerpt: "",
    });
    expect(saved.history[1]).toEqual(history[1]);
    page.api.mockRejectedValueOnce(network);
    page.tab = "project";
    await act(async () => root.render(<InspectPage key="offline" />));
    const view = rendered.get(cached.id)!;
    const sections = view
      .filter((n) => n.type === SourceDetails)
      .map((n) => walk(SourceDetails(n.props)));
    expect(sections[0]).toContain("note a");
    expect(sections[0]).not.toContain("task quote a");
    expect(view.map((n) => n.props?.body)).not.toContain("target body");
    if (!single) {
      expect(sections[1]).toContain("task quote a");
      expect(sections[1]).toContain("note c");
      expect(view.map((n) => n.props?.body)).toContain("version one");
    }
  },
);

let editor: any[];
function InspectProject(props: Parameters<typeof ProjectCard>[0]) {
  editor = walk(ProjectCard(props));
  return null;
}
function ProjectPage() {
  const cards = InspectPage();
  const props = slot(ProjectCard);
  return (
    <>
      {cards}
      {props && <InspectProject {...props} />}
    </>
  );
}

function transition(readable = false) {
  const [first, second] = cardLists().project.items;
  const notes = readable ? ["a", "c"] : ["a"];
  const extra = {
    ...first.sources[0],
    id: "c",
    note_id: "c",
    excerpt: "note c",
  };
  const old = {
    ...first,
    sources: readable ? [...first.sources, extra] : first.sources,
    updated_at: "2026-01-01",
    scope_json: { kind: "selected_notes", note_ids: notes },
  };
  const lost = cardLists(true).project.items[0];
  const history = {
    revision: old.revision,
    updated_at: old.updated_at,
    body: readable ? old.body : "",
    sources: readable ? old.sources : lost.sources,
  };
  const current = {
    ...lost,
    revision: "3",
    request_id: "new",
    history: [history],
  };
  const list = (c: unknown) => ({ items: [c, second], next_offset: null });
  return {
    epoch: "epoch",
    lid: "lib",
    notes: [...notes, "b"],
    tasks: ["ta", "tb"],
    id: old.id,
    other_id: second.id,
    warm: list(old),
    job: { id: "new", result_json: { answer: "draft" } },
    saved: { ids: [old.id] },
    review: list(current),
    restored: list({
      ...old,
      revision: "3",
      request_id: "new",
      history: [{ ...history, body: old.body, sources: old.sources }],
    }),
    body: old.body,
    readable,
  };
}
const transitions = [transition(), transition(true)];
for (const sample of transitions)
  it.each([false, true])(
    sample.readable
      ? "keeps r1 readable via its other note when r3 loses its task (read-only storage %s)"
      : "masks former current r1 after the post-save list failed (read-only storage %s)",
    async (blocked) => {
      setup();
      page.epoch = sample.epoch;
      page.scope = sample.lid + "." + sample.epoch;
      page.data.notes = sample.notes.map((id) => ({
        id,
        title: "same",
        section: "work",
      }));
      page.data.tasks = sample.tasks.map((id) => ({ id }));
      const { api } =
        await vi.importActual<typeof import("../src/data/session")>(
          "../src/data/session",
        );
      page.api.mockImplementation(api);
      const fetch = vi.fn().mockRejectedValue(TypeError("offline"));
      vi.stubGlobal("fetch", fetch);
      const respond = (data: unknown) =>
        fetch.mockResolvedValueOnce(Response.json({ data }));
      const key = "gulunote.cards." + sample.epoch + ".project.true";
      const cached = () =>
        JSON.parse(localStorage.getItem(key)!).find(
          (c: any) => c.id === sample.id,
        );
      const view = () => rendered.get(sample.id)!;
      respond(sample.warm);
      await act(async () => root.render(<ProjectPage />));
      expect(cached().body).toBe(sample.body);
      if (!sample.readable) {
        const regenerate = view().find(
          (n) => n.props?.children === "重新生成接续草稿",
        );
        await act(async () => regenerate.props.onClick());
        await act(async () =>
          editor
            .find((n) => n.type === TaskSourcesPicker)
            .props.onChange([sample.tasks[0]]),
        );
        const runner = editor.find((n) => n.type === WorkflowRunner).props;
        expect(runner.scope.task_ids).toEqual([sample.tasks[0]]);
        const save = walk(runner.children(sample.job)).find(
          (n) => n.props?.children === "确认保存接续卡",
        );
        page.saveProject.mockReset().mockResolvedValueOnce(sample.saved);
        await act(async () => save.props.onClick());
        expect(page.saveProject).toHaveBeenCalledWith(
          "/ai/cards",
          expect.objectContaining({
            card_id: sample.id,
            expected_revision: "1",
            request_id: sample.job.id,
          }),
          sample.job.id,
        );
        expect(fetch).toHaveBeenCalledTimes(2);
        expect(fetch.mock.calls[1][0]).toBe(
          "/api/v1/ai/cards?kind=project&due=false&offset=0",
        );
        expect(cached().revision).toBe("1");
        expect(cached().body).toBe(sample.body);
        expect(slot(KnowledgeCardView).offline).toBe(true);
      }
      const original = cached();
      const task = original.sources.find((s: any) => s.kind === "task");
      const separate = JSON.stringify([
        { ...original, revision: "99" },
        { ...original, updated_at: "2026-02-02" },
        { ...original, request_id: undefined },
        ...[
          { id: sample.tasks[1] },
          { note_id: undefined },
          { content_hash: undefined },
          { source_revision: 2 },
        ].map((fields) => ({ ...original, sources: [{ ...task, ...fields }] })),
      ]);
      localStorage.setItem(key + ".variants", separate);
      const write =
        blocked &&
        vi.spyOn(localStorage, "setItem").mockImplementation(() => {
          throw Error("read only");
        });
      page.tab = "review";
      respond(sample.review);
      await act(async () => root.render(<ProjectPage key="review" />));
      expect(view()).toContain("来源当前不可用，旧摘录已隐藏。");
      const displayed = () =>
        nodes.find(
          (n) => n.type === KnowledgeCardView && n.props.card.id === sample.id,
        ).props.card;
      expect(displayed().body).toBe("");
      expect(displayed().history.at(-1).body).toBe(
        sample.readable ? sample.body : "",
      );
      page.tab = "project";
      await act(async () => root.render(<ProjectPage key="offline" />));
      const check = (c: any) => {
        expect(c.revision).toBe("1");
        expect(c.sources.find((s: any) => s.kind === "note").status).toBe(
          "current",
        );
        if (sample.readable) {
          expect(c.body).toBe(sample.body);
          expect(c.state).toBe("current");
          return;
        }
        expect(c.state).toBe("missing");
        expect(c.body).toBe("");
        expect(c.payload.answer).toBeUndefined();
        expect(c.sources.find((s: any) => s.kind === "task")).toMatchObject({
          status: "missing",
          excerpt: "",
          current_excerpt: "",
        });
      };
      expect(localStorage.getItem(key + ".variants")).toBe(separate);
      check(displayed());
      expect(view()).toContain(
        original.sources.find((s: any) => s.kind === "note").excerpt,
      );
      if (sample.readable) expect(view()).toContain(task.excerpt);
      else expect(view()).not.toContain(task.excerpt);
      if (!write) check(cached());
      else {
        expect(cached()).toEqual(original);
        write.mockRestore();
      }
      expect(rendered.has(sample.other_id)).toBe(true);
      if (!sample.readable)
        expect(view().map((n) => n.props?.body)).not.toContain(sample.body);
      respond(sample.restored);
      await focus();
      await act(async () => root.render(<ProjectPage key="restored" />));
      expect(cached().history.at(-1).body).toBe(sample.body);
    },
  );

it.each(["history", "live"])(
  "requires a fresh selection for a detached PDF (%s) without sending the draft",
  async (path) => {
    await open();
    const pending = {
      ...turn,
      state: "needs_confirmation",
      error: "ASSET_DELETED",
      result_json: null,
    };
    if (path === "history") {
      page.api.mockResolvedValueOnce({ items: [pending], next_before: null });
      await focus();
    } else {
      page.ask.mockImplementationOnce(async (_q, _scope, _data, _signal, progress) => {
        progress(pending);
        throw Error(pending.error);
      });
      await act(async () => messages().submit("original"));
    }
    const props = messages();
    const blocked = props.entries.find((e: any) => e.status === pending.state);
    expect(blocked.error).toContain("附件已解绑或删除");
    const render = (locked: boolean) =>
      walk(ConversationMessages({ ...props, entries: [blocked], locked }));
    const button = (locked: boolean) =>
      render(locked).find((e) => e.props?.children === "重新选择资料").props;
    expect(render(false)).toContain("需要重新确认。请重新选择资料，核对发送预览后再确认发送。");
    expect(render(false)).not.toContain("用当前配置重试");
    expect(button(true).disabled).toBe(true);
    expect(button(false).disabled).toBe(false);
    const before = page.ask.mock.calls.length;
    await act(async () => button(false).onClick());
    expect(slot("textarea").value).toBe("local input");
    expect(nodes.find((e) => e.props?.children === "确认范围").props.disabled).toBe(true);
    expect(page.ask.mock.calls).toHaveLength(before);
  },
);

it("全局依据跨轮保留并沿用会话，取消预览保留输入，手动关闭后恢复原选择", async () => {
  setup();
  page.ask.mockReset();
  sessionStorage.setItem(
    "gulunote.assistant.view",
    JSON.stringify({
      id: "s",
      question: "列出本周所有待办",
      scope: "objects",
      selected: ["n"],
      taskIds: ["t"],
      projectIds: ["p"],
      includeTasks: true,
      pdfIds: ["pdf"],
      pageInputs: { pdf: "1" },
      archived: true,
    }),
  );
  page.api.mockResolvedValue(history);
  await act(async () => root.render(<Chat />));
  const basis = () => nodes.find((n) => n.props?.role === "switch").props;
  const send = () => act(async () => messages().submit());
  const toggle = () => act(async () => basis().onClick());
  expect(basis()["aria-checked"]).toBe(false);
  await toggle();
  expect(basis()["aria-checked"]).toBe(true);
  await toggle();
  expect(nodes).toContain("1 篇笔记 · 1 项任务 · 1 个项目");
  await toggle();
  page.ask.mockRejectedValueOnce(
    new DOMException("cancel", "PreviewCancelled"),
  );
  await send();
  const args = page.ask.mock.calls[0];
  expect(args[1]).toBe("all");
  expect(args[5]).toBe(false);
  expect(args[6]).toBeUndefined();
  expect(args[7].includeGlobal).toBe(true);
  for (const prop of [
    "includeTasks",
    "taskIds",
    "projectIds",
    "pdfIds",
    "collectionId",
  ])
    expect(args[7]).not.toHaveProperty(prop);
  expect(slot("textarea").value).toBe("列出本周所有待办");
  expect(messages().entries.map((e: any) => e.id)).toEqual(["one"]);
  expect(basis()["aria-checked"]).toBe(true);
  const response = {
    requestId: "second",
    sessionId: "global",
    text: "本周有三项待办",
    evidence: [],
  };
  page.ask.mockResolvedValueOnce(response);
  page.api.mockResolvedValue({
    items: [
      {
        ...turn,
        id: "second",
        session_id: "global",
        scope_json: { kind: "all", include_global: true },
      },
    ],
    next_before: null,
  });
  await send();
  expect(messages().entries.map((e: any) => e.id)).toEqual(["second"]);
  expect(basis()["aria-checked"]).toBe(true);
  expect(
    JSON.parse(sessionStorage.getItem("gulunote.assistant.view")!),
  ).toMatchObject({ includeGlobal: true, globalSession: true, id: "global" });
  page.ask.mockResolvedValueOnce({ ...response, requestId: "third" });
  await act(async () => messages().submit("按项目分组"));
  const followUp = page.ask.mock.calls.at(-1)!;
  expect(followUp[6]).toBe("global");
  expect(followUp[7].includeGlobal).toBe(true);
  expect(basis()["aria-checked"]).toBe(true);
  await toggle();
  expect(basis()["aria-checked"]).toBe(false);
  page.ask.mockRejectedValueOnce(
    new DOMException("cancel", "PreviewCancelled"),
  );
  await act(async () => messages().submit("原范围"));
  const next = page.ask.mock.calls.at(-1)!;
  expect(next[1]).toEqual(["n"]);
  expect(next[5]).toBe(true);
  expect(next[6]).toBeUndefined();
  expect(next[7]).not.toHaveProperty("includeGlobal");
  expect(next[7]).toMatchObject({
    taskIds: ["t"],
    projectIds: ["p"],
    pdfIds: ["pdf"],
  });
});

it("新对话记住全局偏好，指定项目入口优先使用原资料，关闭后不再默认开启", async () => {
  setup();
  page.api.mockResolvedValue(history);
  const basis = () => nodes.find((n) => n.props?.role === "switch").props;
  const openFresh = async (search = "") => {
    await act(async () => root.render(null));
    sessionStorage.removeItem("gulunote.assistant.view");
    vi.stubGlobal("location", { search });
    await act(async () => root.render(<Chat />));
    return basis()["aria-checked"];
  };
  expect(await openFresh()).toBe(false);
  await act(async () => basis().onClick());
  expect(await openFresh()).toBe(true);
  expect(await openFresh("?project=p")).toBe(false);
  expect(await openFresh()).toBe(true);
  await act(async () => basis().onClick());
  expect(await openFresh()).toBe(false);
});

it("新对话快捷入口保护尚未发送的问题，取消操作保留原对话", async () => {
  await open();
  const confirm = vi.fn().mockReturnValueOnce(false).mockReturnValueOnce(true);
  const release = registerConfirm(confirm);
  try {
    const start = () =>
      act(async () =>
        nodes.find((n) => n.props?.["aria-label"] === "新对话").props.onClick(),
      );
    await start();
    expect(slot("textarea").value).toBe("local input");
    expect(messages().entries[0].id).toBe("one");
    await start();
    expect(slot("textarea").value).toBe("");
    expect(messages().entries).toHaveLength(0);
    expect(confirm).toHaveBeenCalledTimes(2);
    expect(confirm).toHaveBeenCalledWith(
      expect.objectContaining({ danger: true, confirm: "新建对话" }),
    );
  } finally {
    release();
  }
});

it("关闭问答时空白会话只引导连接服务，隐藏不可用的操作", async () => {
  setup();
  page.ai = false;
  sessionStorage.removeItem("gulunote.assistant.view");
  await act(async () => root.render(<Chat />));
  expect(nodes).toContain("前往 AI 服务");
  expect(nodes).not.toContain("发送问题");
  expect(nodes).not.toContain("比较资料");
  expect(nodes.some((e) => e.props?.["aria-label"] === "新对话")).toBe(false);
});

it("关闭问答不影响查看历史或保留未发送的问题", async () => {
  setup();
  page.ai = false;
  page.api.mockResolvedValue(history);
  await act(async () => root.render(<Chat />));
  expect(messages().entries[0].answer.text).toBe("answer");
  expect(messages().ready).toBeFalsy();
  expect(slot("textarea").value).toBe("local input");
});

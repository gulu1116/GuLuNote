import "fake-indexeddb/auto";
import { afterEach, expect, it, vi } from "vitest";
import { act, Children, isValidElement, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { Assistant } from "../src/pages/Assistant";
import { Knowledge } from "../src/pages/Knowledge";
import { Conversations } from "../src/components/Conversations";
import { ConversationMessages } from "../src/components/ConversationMessages";
import { KnowledgeCardView } from "../src/components/KnowledgeCardView";

const page = vi.hoisted(() => ({
  api: vi.fn(),
  ask: vi.fn(),
  scope: "lib.epoch.1",
  data: {
    notes: [{ id: "n", title: "source", section: "work" }],
    folders: [],
    tasks: [],
    assets: [],
    preferences: {},
  },
}));
vi.mock("../src/data/context", () => ({
  useLibrary: () => ({ data: page.data }),
}));
vi.mock("../src/data/server", () => ({
  api: page.api,
  resetConversation: vi.fn(),
  recoveryScope: () => page.scope,
  getLibraryEpoch: () => "epoch",
  capabilities: () => ({ ai: true }),
}));
vi.mock("../src/data/repository", () => ({
  demoMode: false,
  askLibrary: page.ask,
}));
vi.mock("../src/components/ResizeHandle", () => ({
  ResizeHandle: vi.fn(),
  usePanelWidth: () => [400, vi.fn()],
  useAvailableWidth: () => 1200,
}));
vi.mock("../src/lib/providers", () => ({ providerReady: () => true }));
vi.mock("react-router-dom", async (load) => ({
  ...(await load<typeof import("react-router-dom")>()),
  useNavigate: () => vi.fn(),
  useSearchParams: () => [new URLSearchParams("tab=project"), vi.fn()],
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
let nodes: any[], root: ReturnType<typeof createRoot>;
function walk(node: ReactNode): any[] {
  return Children.toArray(node).flatMap((el: any): any[] =>
    isValidElement(el) ? [el, ...walk((el.props as any).children)] : [el],
  );
}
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
const open = async (chat = true) => {
  page.scope = "lib.epoch.1";
  page.api.mockReset().mockResolvedValue(chat ? history : cards);
  const contents = new Map<string, string>();
  contents.set(
    "gulunote.assistant.view",
    JSON.stringify({ id: "s", scope: "all", question: "local input" }),
  );
  const storage = {
    removeItem: (k: string) => contents.delete(k),
    getItem: (k: string) => contents.get(k) || null,
    setItem: (k: string, v: string) => contents.set(k, v),
  };
  vi.stubGlobal("sessionStorage", storage);
  vi.stubGlobal("localStorage", storage);
  const win = Object.assign(new EventTarget(), {
    HTMLIFrameElement: class {},
    matchMedia: () => ({ matches: false }),
  });
  const doc = Object.assign(new EventTarget(), {
    nodeType: 9,
    defaultView: win,
    body: {},
  });
  vi.stubGlobal("window", win);
  vi.stubGlobal("document", doc);
  vi.stubGlobal("location", { search: "" });
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  root = createRoot(
    Object.assign(new EventTarget(), {
      nodeType: 1,
      tagName: "DIV",
      nodeName: "DIV",
      ownerDocument: doc,
      namespaceURI: "http://www.w3.org/1999/xhtml",
    }) as unknown as HTMLElement,
  );
  await act(async () => root.render(chat ? <Chat /> : <Library />));
};
afterEach(async () => {
  if (root) await act(async () => root.unmount());
  vi.unstubAllGlobals();
});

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

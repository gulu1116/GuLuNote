import { act } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { testRoot, walk } from "./react-host";
import { AutoRules } from "../src/components/AutoRules";
import { ErrorMessage } from "../src/components/Primitives";
import { registerConfirm } from "../src/lib/confirm";

const session = vi.hoisted(() => ({
  library: "first.a",
  notify: new Set<() => void>(),
  write: vi.fn(),
  read: vi.fn(),
}));
vi.mock("../src/data/context", () => ({
  useLibrary: () => ({ data: {
    folders: [{ id: "f", name: "old folder", section: "work", parentId: null }],
    taskScope: { library_id: "first", library_epoch: "a" },
  } }),
}));
vi.mock("../src/data/session", () => ({
  api: (path: string) => session.read(path),
  write: session.write,
  connect: async () => ({ sections: [{ code: "inbox", root_folder_id: "inbox" }] }),
  libraryScope: () => session.library,
  recoveryScope: () => session.library + ".1",
  subscribeSession: (update: () => void) => {
    session.notify.add(update);
    return () => { session.notify.delete(update); };
  },
}));

let root: ReturnType<typeof testRoot>;
let nodes: any[];
function Reader() {
  nodes = walk(AutoRules({ onEnable: vi.fn(), saving: false }));
  return null;
}
const field = () => nodes.find((n) => n.type === "input" && n.props.maxLength === 128)?.props;
const click = (label: string) =>
  act(async () => { nodes.find((n) => n.props?.children === label).props.onClick(); });
const switchTo = (library: string) =>
  act(async () => {
    session.library = library;
    for (const update of session.notify) update();
  });
async function open() {
  session.library = "first.a";
  session.write.mockReset();
  session.read.mockImplementation(async (path: string) => {
    if (path === "/sections") return { items: [{ code: "inbox", root_folder_id: "inbox" }] };
    if (path === "/providers") return { items: [{ id: "p", kind: "mock" }] };
    return { can_manage: true, verified: ["p"], ai: true, automation: true, items: [{
      id: "r", name: session.library, provider_id: "p", keywords_json: [], tag_names_json: [],
      source_folder_id: "inbox", mode: "suggest", daily_limit: 5, revision: "1",
    }] };
  });
  root = testRoot();
  await act(async () => root.render(<Reader />));
}
afterEach(async () => {
  await act(async () => root.unmount());
  vi.unstubAllGlobals();
});

it("does not enable a rule in another library after confirmation", async () => {
  await open();
  let confirm!: () => void;
  const stop = registerConfirm(() => new Promise((resolve) => { confirm = () => resolve(true); }));
  try {
    await click("启用规则");
    await switchTo("other.a");
    await act(async () => confirm());
    expect(session.write).not.toHaveBeenCalled();
    expect(nodes).toContain("other.a");
    expect(nodes).not.toContain("first.a");
  } finally {
    stop();
  }
});

it("keeps unsaved rule names and folder choices with their library and epoch", async () => {
  await open();
  await click("新建规则");
  await act(async () => field().onChange({ target: { value: "my rule" } }));
  expect(nodes).toContain("工作 / old folder");
  await switchTo("other.a");
  expect(field()).toBeUndefined();
  await click("新建规则");
  expect(field().value).toBe("");
  expect(nodes).not.toContain("工作 / old folder");
  await switchTo("first.b");
  expect(field()).toBeUndefined();
  await switchTo("first.a");
  expect(field().value).toBe("my rule");
});

it("ignores errors from a superseded rule refresh", async () => {
  await open();
  let fail!: () => void;
  session.read.mockImplementationOnce(() => new Promise((_, reject) => {
    fail = () => reject(Error("outdated"));
  }));
  const refresh = () => act(async () => { window.dispatchEvent(new Event("focus")); });
  await refresh();
  await refresh();
  await act(async () => fail());
  expect(nodes.find((n) => n.type === ErrorMessage).props.message).toBe("");
});

it.each([true, false])("waits for a pending save on return to the same library (%s)", async (success) => {
  await open();
  await click("新建规则");
  await act(async () => field().onChange({ target: { value: "draft" } }));
  let finish!: () => void;
  session.write.mockReturnValueOnce(new Promise((resolve, reject) => {
    finish = () => success ? resolve({}) : reject(Error("write failed"));
  }));
  await act(async () => {
    nodes.find((n) => n.type === "form").props.onSubmit({ preventDefault() {} });
  });
  expect(session.write).toHaveBeenCalledOnce();
  await switchTo("other.a");
  await click("新建规则");
  await act(async () => field().onChange({ target: { value: "other" } }));
  await switchTo("first.a");
  expect(field()).toBeUndefined();
  await act(async () => finish());
  expect(field()?.value).toBe(success ? undefined : "draft");
  expect(nodes.find((n) => n.type === ErrorMessage).props.message).toBe(success ? "" : "write failed");
  await switchTo("other.a");
  expect(field().value).toBe("other");
});

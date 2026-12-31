import { act } from "react";
import { afterEach, expect, it, vi } from "vitest";
import {
  ToolDraft, useField, useToolForm, useToolLink, useToolOperation, useToolScope,
} from "../src/hooks/tool-draft";
import { useRoutine } from "../src/routines/shared";
import { testRoot } from "./react-host";

const client = vi.hoisted(() => ({
  api: vi.fn(),
  write: vi.fn(),
  library: "first.a",
  listeners: new Set<() => void>(),
}));
vi.mock("../src/data/session", () => ({
  api: client.api, write: client.write,
  libraryScope: () => client.library,
  recoveryScope: () => client.library,
  subscribeSession: (fn: () => void) => {
    client.listeners.add(fn);
    return () => { client.listeners.delete(fn); };
  },
}));

let root: ReturnType<typeof testRoot>;
let panel: ReturnType<typeof useRoutine>;
function Screen({ path, day }: { path: string; day: string }) {
  const query = path === "/focus" ? "?day=" : "?week=";
  panel = useRoutine(path, query + day, 30000);
  return null;
}
afterEach(async () => {
  await act(async () => root.unmount());
  client.library = "first.a";
  vi.resetAllMocks();
  vi.unstubAllGlobals();
});

it.each(["/habits", "/focus"])("refreshes the current selection after a slow %s write", async (path) => {
  root = testRoot({ body: {} }, { setInterval, clearInterval });
  client.api.mockImplementation(async (url: string) => ({ today: url.split("=")[1] }));
  let release!: () => void;
  client.write.mockReturnValue(new Promise((resolve) => { release = () => resolve({ ok: true }); }));
  const open = (day: string) => act(async () => root.render(<Screen path={path} day={day} />));
  await open("2026-12-14");
  await act(async () => { void panel.submit({}); });
  expect(panel.busy).toBe(true);
  await open("2026-12-21");
  expect(panel.data?.today).toBe("2026-12-21");
  await act(async () => release());
  expect(panel.data?.today).toBe("2026-12-21");
  expect(client.api.mock.calls.map(([url]) => url.split("=")[1])).toEqual([
    "2026-12-14", "2026-12-21", "2026-12-21",
  ]);
  expect(panel.busy).toBe(false);
});

it("ignores an old confirmation even after leaving and reopening the same library", async () => {
  root = testRoot({ body: {} }, { setInterval, clearInterval });
  client.api.mockImplementation(async () => ({ today: client.library }));
  const open = async (library: string) => {
    await act(async () => {
      client.library = library;
      for (const update of client.listeners) update();
      root.render(<Screen path="/focus" day="2026-12-22" />);
    });
  };
  await open("first.a");
  const before = panel;
  await open("second.a");
  await open("first.a");
  client.api.mockClear();
  await act(async () => { await before.submit({ action: "cancel" }); });
  expect(client.write).not.toHaveBeenCalled();
  expect(client.api).not.toHaveBeenCalled();
  await act(async () => { await panel.submit({ action: "pause" }); });
  expect(client.write).toHaveBeenCalledOnce();
  expect(client.api).toHaveBeenCalledOnce();
});

it("does not continue to diary creation or refresh after the user left the panel", async () => {
  root = testRoot({ body: {} }, { setInterval, clearInterval });
  let finish!: () => void;
  client.write.mockReturnValue(new Promise((resolve) => {
    finish = () => resolve({ diary: "write" });
  }));
  await act(async () => root.render(<Screen path="/habits" day="2026-12-14" />));
  let result!: Promise<any>;
  await act(async () => { result = panel.submit({ action: "check" }); });
  await act(async () => root.render(null));
  client.api.mockClear();
  finish();
  expect(await result).toBeUndefined();
  expect(client.api).not.toHaveBeenCalled();
});

it("keeps unsent fields and a pending receipt only in their original tool and access", async () => {
  root = testRoot();
  let title!: string;
  let update!: (title: string) => void;
  let op!: ReturnType<typeof useToolOperation>;
  let entry!: URLSearchParams | null;
  const query = new URLSearchParams("note=entry");
  function Form() {
    [title, update] = useField("title", "");
    entry = useToolLink(query);
    op = useToolOperation();
    return null;
  }
  function View({ tool }: { tool: string }) {
    const { access, draft } = useToolScope(tool, query);
    // The real route renders a different lazy panel for each tool.
    return (
      <ToolDraft.Provider key={access} value={draft}>
        <Form key={tool} />
      </ToolDraft.Provider>
    );
  }
  async function open(library: string, tool = "habits") {
    await act(async () => {
      client.library = library;
      for (const notify of client.listeners) notify();
      root.render(<View tool={tool} />);
    });
  }
  await open("first.a");
  await act(async () => update("read"));
  const receipt = op.id({ title });
  expect(entry).toBe(query);
  await open("first.b");
  expect(title).toBe("");
  expect(entry).toBeNull();
  expect(op.id({ title: "read" })).not.toBe(receipt);
  await act(async () => update("swim"));
  await open("first.a");
  expect(title).toBe("read");
  expect(op.id({ title })).toBe(receipt);
  op.clear();
  expect(op.id({ title })).not.toBe(receipt);
  await open("first.b");
  expect(title).toBe("swim");
  await open("first.b", "dates");
  expect(title).toBe("");
  await open("first.b");
  expect(title).toBe("");
});


it("only closes the form that was open at submission, even for the same item", async () => {
  root = testRoot();
  let form!: ReturnType<typeof useToolForm>;
  function Owner() {
    form = useToolForm();
    return null;
  }
  await act(async () => root.render(<Owner />));
  const background = form.atSubmit();
  form.ref({} as HTMLFormElement);
  const original = form.atSubmit();
  await act(async () => root.render(<Owner />));
  expect(background()).toBe(false);
  expect(original()).toBe(true);
  form.ref(null);
  form.ref({} as HTMLFormElement);
  expect(original()).toBe(false);
  expect(form.atSubmit()()).toBe(true);
});

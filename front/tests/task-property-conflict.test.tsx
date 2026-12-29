import { afterEach, expect, it, vi } from "vitest";
import { act, Children, isValidElement, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { TaskDialog } from "../src/components/TaskDialog";
import { PropertiesPanel } from "../src/components/PropertiesPanel";
import { Modal } from "../src/components/Primitives";
import { readTask, submitTask } from "../src/data/tasks";
import type { Task } from "../src/data/types";

const lib = vi.hoisted(() => ({
  api: vi.fn(),
  runTask: vi.fn(),
  mode: "api",
  data: {} as any,
}));
vi.mock("../src/data/context", () => ({ useLibrary: () => lib }));
vi.mock("../src/data/session", () => ({
  api: lib.api,
  capabilities: () => ({ projects_enabled: true }),
}));
vi.mock("../src/components/ResizeHandle", () => ({
  usePanelWidth: () => [400, vi.fn()],
  useAvailableWidth: () => 1200,
}));
vi.mock("react-dom", async (load) => ({
  ...(await load<typeof import("react-dom")>()),
  createPortal: (node: ReactNode) => node,
}));

const raw = {
  id: "t",
  library_id: "L",
  library_epoch: "E",
  revision: "3",
  edit_token: "old",
  title: "title",
  description: "draft",
  plan_kind: "none",
  remark: "old-r",
  next_step: "old-n",
  note_ids: ["a", "b"],
  note_links: [{ note_id: "a" }, { note_id: "b" }],
};
const fresh = {
  ...raw,
  revision: "4",
  edit_token: "fresh",
  remark: "remote-r",
  next_step: "remote-n",
};
let task: Task,
  root: ReturnType<typeof createRoot>,
  nodes: any[],
  notice: string;
function walk(node: ReactNode): any[] {
  return Children.toArray(node).flatMap((el: any): any[] =>
    isValidElement(el) ? [el, ...walk((el.props as any).children)] : [el],
  );
}
function Dialog(props: Parameters<typeof Modal>[0]) {
  const tree = Modal(props);
  tree.props.ref.current = Object.assign(new EventTarget(), {
    showModal: vi.fn(),
    querySelector: () => null,
    close: vi.fn(),
  });
  nodes = walk(tree);
  notice = nodes.filter((e) => typeof e === "string").join("");
  return null;
}
function Panel(props: Parameters<typeof PropertiesPanel>[0]) {
  const panel = walk(PropertiesPanel(props));
  nodes = panel;
  const dialog = panel.find((e) => e.type === Modal);
  return dialog ? <Dialog {...dialog.props} /> : null;
}
function Editor({ element }: { element: any }) {
  const outer = element.type(element.props);
  const child = walk(outer).find((e) => e.type === PropertiesPanel);
  return <Panel {...child.props} />;
}
function Page() {
  const element = TaskDialog({ task, onClose: vi.fn() });
  return <Editor key={element.key} element={element} />;
}
const render = () => act(async () => root.render(<Page />));
const button = (name: string) =>
  nodes.find(
    (e) =>
      e.type === "button" && walk(e.props.children).join("").includes(name),
  )?.props;
const click = (name: string) =>
  act(async () => {
    expect(button(name).disabled).toBeFalsy();
    await button(name).onClick();
  });
const field = (index: number) =>
  nodes.filter((e) => e.props?.["data-property"])[index]?.props;
async function open(index: number) {
  vi.clearAllMocks();
  task = readTask(raw);
  lib.data = { taskScope: task.scope, tasks: [task], notes: [] };
  const win = Object.assign(new EventTarget(), { HTMLIFrameElement: class {} });
  const doc = Object.assign(new EventTarget(), {
    nodeType: 9,
    defaultView: win,
    body: {},
  });
  vi.stubGlobal("HTMLButtonElement", class {});
  vi.stubGlobal("HTMLSelectElement", class {});
  vi.stubGlobal("window", win);
  vi.stubGlobal("document", doc);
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
  await render();
  await click("属性");
  await act(async () => field(index).onChange({ target: { value: "local" } }));
}
afterEach(async () => {
  if (root) await act(async () => root.unmount());
  vi.unstubAllGlobals();
});
for (const [i, key, label] of [
  [0, "remark", "备注"],
  [1, "next_step", "下一步"],
] as const) {
  it.each(["refresh", "reject"])(
    "retains " + key + " until explicit reselection on %s",
    async (when) => {
      await open(i);
      const writes: any[] = [];
      lib.runTask.mockImplementation(async (c) => {
        const result = await submitTask(c, async (_, opts) => {
          const body = JSON.parse(String(opts?.body));
          writes.push(body);
          if (body.edit_token === "old")
            throw Object.assign(Error("conflict"), { status: 409 });
          return { ...fresh, ...body.fields, revision: "5", edit_token: "ok" };
        });
        return { tasks: [readTask(result)] };
      });
      if (when === "reject") {
        lib.api.mockResolvedValueOnce(fresh);
        await click("保存属性");
        expect(lib.api).toHaveBeenCalledWith("/tasks/t");
        expect(writes[0]).toMatchObject({
          edit_token: "old",
          expected_revision: "3",
        });
      } else {
        lib.data.tasks = [readTask(fresh)];
        await render();
      }
      expect(notice).toContain(fresh[key]);
      expect(notice).toContain(raw[key]);
      expect(field(i).value).toBe("local");
      expect(button("保存属性").disabled).toBe(true);
      await click("仅重选本机" + label);
      expect(writes.length).toBe(when === "reject" ? 1 : 0);
      await click("保存属性");
      expect(writes.at(-1)).toMatchObject({
        edit_token: "fresh",
        expected_revision: "4",
      });
      expect(writes.at(-1).fields).toEqual({ [key]: "local" });
      if (when === "reject")
        expect(writes[0].operation_id).not.toBe(writes[1].operation_id);
      expect(button("属性").disabled).toBeFalsy();
    },
  );
}
it.each([
  null,
  { ...fresh, id: "x" },
  { ...fresh, library_epoch: "other" },
  { ...fresh, library_id: "other" },
  { ...fresh, title: undefined },
  { ...fresh, title: " " },
  { ...fresh, description: undefined },
  { ...fresh, description: null },
  { ...fresh, remark: undefined },
  { ...fresh, edit_token: null },
])("masks unavailable rereads and discards explicitly %j", async (row) => {
  await open(0);
  lib.runTask.mockRejectedValueOnce(Error("conflict"));
  if (row) lib.api.mockResolvedValueOnce(row);
  else lib.api.mockRejectedValueOnce(Error("403"));
  await click("保存属性");
  expect(notice).toContain("不可读取");
  expect(button("仅重选本机")).toBeUndefined();
  expect(lib.api).toHaveBeenCalledTimes(1);
  expect(notice).not.toContain("remote");
  expect(button("保存属性").disabled).toBe(true);
  expect(field(0).value).toBe("local");
  await act(async () =>
    nodes
      .find((e) => e.type === "fieldset")
      .props.onKeyDown({
        key: "Escape",
        nativeEvent: {},
        preventDefault: vi.fn(),
        stopPropagation: vi.fn(),
      }),
  );
  expect(button("保存属性")).toBeUndefined();
  expect(lib.runTask).toHaveBeenCalledTimes(1);
});
it("keeps local property edits during IME input and Shift+Enter", async () => {
  await open(0);
  const group = nodes.find((e) => e.type === "fieldset").props;
  const press = (key: string, options = {}) => {
    const preventDefault = vi.fn();
    group.onKeyDown({
      key,
      nativeEvent: {},
      preventDefault,
      stopPropagation: vi.fn(),
      ...options,
    });
    expect(preventDefault).not.toHaveBeenCalled();
  };
  for (const key of ["Enter", "Escape", "ArrowDown"]) {
    press(key, { keyCode: 229 });
    press(key, { nativeEvent: { isComposing: true } });
    group.onCompositionStart();
    press(key);
    group.onCompositionEnd();
  }
  press("Enter", { shiftKey: true });
  expect(lib.runTask).not.toHaveBeenCalled();
  expect(field(0).value).toBe("local");
  expect(button("保存属性").disabled).toBeFalsy();
});
it("keeps switched objects separate", async () => {
  await open(1);
  task = readTask({ ...fresh, id: "another" });
  lib.data.tasks = [task];
  await render();
  expect(button("保存属性")).toBeUndefined();
  await click("属性");
  expect(field(1).value).toBe("remote-n");
});

it("accepts an empty description and nullable properties, but waits for confirmation", async () => {
  await open(0);
  lib.runTask.mockRejectedValueOnce(Error("conflict"));
  lib.api.mockResolvedValueOnce({
    ...fresh,
    description: "",
    next_step: null,
    remark: null,
  });
  await click("保存属性");
  await click("仅重选本机备注");
  expect(field(0).value).toBe("local");
  expect(lib.runTask).toHaveBeenCalledTimes(1);
  expect(button("保存属性").disabled).toBeFalsy();
});

it.each(["title", "description"])(
  "rejects a partial live row without %s",
  async (key) => {
    await open(1);
    lib.data.tasks = [readTask({ ...fresh, [key]: undefined })];
    await render();
    expect(field(1).value).toBe("local");
    expect(button("仅重选本机")).toBeUndefined();
    expect(button("保存属性").disabled).toBe(true);
    expect(lib.runTask).not.toHaveBeenCalled();
    expect(lib.api).not.toHaveBeenCalled();
  },
);

import "fake-indexeddb/auto";
import { act } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import Focus from "../src/routines/Focus";
import { testRoot, walk } from "./react-host";

const { api, submit, session } = vi.hoisted(() => ({
  api: vi.fn(), submit: vi.fn(), session: { scope: "test" },
}));
vi.mock("../src/data/session", () => ({ api, libraryScope: () => session.scope }));
vi.mock("../src/routines/shared", () => ({
  useRoutine: () => ({ data: { week: { days: [] } }, submit }),
}));

let root: ReturnType<typeof testRoot>;
afterEach(async () => {
  if (root) await act(async () => root.unmount());
  vi.useRealTimers();
  vi.unstubAllGlobals();
  session.scope = "test";
  vi.resetAllMocks();
});

const link = { kind: "note", id: "linked", title: "星空手记" };
const manual = { kind: "task", id: "chosen", title: "留白" };

async function openPicker(query: string) {
  vi.stubGlobal("localStorage", { getItem: () => null });
  let nodes: any[] = [];
  function Screen() {
    nodes = walk(Focus());
    return null;
  }
  root = testRoot();
  await act(async () =>
    root.render(
      <MemoryRouter initialEntries={["/tools/focus?mini=1" + query]}>
        <Screen />
      </MemoryRouter>,
    ),
  );
  const button = (label: string) =>
    nodes.find(
      (n) => n.type === "button" && n.props.children?.includes?.(label),
    );
  await act(async () => button("关联任务、项目或笔记").props.onClick());
  return { picker: nodes.find((n) => n.props?.pick), button };
}

it.each(["manual", "none", "close"])(
  "a late focus link respects the picker action %s",
  async (action) => {
    let finish!: () => void;
    api.mockReturnValue(
      new Promise((resolve) => {
        finish = () => resolve([link]);
      }),
    );
    const {
      picker: { props: picker },
      button,
    } = await openPicker("&note=linked");
    expect(api.mock.calls[0][0]).toBe("/focus/targets?target_id=linked");
    await act(async () => {
      if (action === "close") picker.close();
      else picker.pick(action === "manual" ? manual : null);
    });
    await act(async () => finish());
    await act(async () => button("开始专注").props.onClick());
    const target =
      action === "close" ? link : action === "manual" ? manual : null;
    expect(submit).toHaveBeenCalledWith({
      action: "start",
      minutes: 25,
      kind: target?.kind,
      target_id: target?.id,
    });
  },
);

it.each(["error", "late"])(
  "a successful focus search replaces a previous %s response",
  async (previous) => {
    const { picker } = await openPicker("");
    let options: any[] = [];
    function Results() {
      options = walk(picker.type(picker.props));
      return null;
    }
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    let finish!: () => void;
    api
      .mockImplementationOnce(() =>
        previous === "error"
          ? Promise.reject(Error("offline"))
          : new Promise((resolve) => {
              finish = () => resolve([link]);
            }),
      )
      .mockResolvedValueOnce([manual]);
    await act(async () => root.render(<Results />));
    await act(async () => {
      vi.advanceTimersByTime(0);
    });
    if (previous === "error") expect(options).toContain("offline");
    const input = options.find((n) => n.type === "input");
    await act(async () => input.props.onChange({ target: { value: "test" } }));
    vi.advanceTimersByTime(149);
    expect(api).toHaveBeenCalledTimes(1);
    await act(async () => {
      vi.advanceTimersByTime(1);
    });
    expect(api.mock.calls[1][0]).toBe("/focus/targets?q=test");
    if (previous === "late") await act(async () => finish());
    expect(options).toContain(manual.title);
    expect(options).not.toContain(link.title);
    expect(options).not.toContain("offline");
  },
);

it("does not store late notification or sound choices under another library", async () => {
  const storage = { getItem: () => null, setItem: vi.fn(), removeItem: vi.fn() };
  vi.stubGlobal("localStorage", storage);
  let finish!: () => void;
  vi.stubGlobal("FileReader", class {
    result = "sample";
    onload!: () => void;
    readAsDataURL() { finish = () => this.onload(); }
  });
  let grant!: (v: string) => void;
  const requestPermission = () => new Promise<string>((resolve) => { grant = resolve; });
  vi.stubGlobal("Notification", { requestPermission });
  root = testRoot();
  Object.assign(window, { Notification });
  let nodes: any[] = [];
  function Screen() {
    nodes = walk(Focus());
    return null;
  }
  await act(async () =>
    root.render(<MemoryRouter initialEntries={["/tools/focus?mini=1"]}><Screen /></MemoryRouter>),
  );
  const controls = nodes.find((n) => n.props?.children?.includes?.(" 计时设置"));
  await act(async () => controls.props.onClick());
  const input = (type: string) =>
    nodes.filter((n) => n.type === "input" && n.props.type === type).at(-1).props;
  const choose = () => {
    input("file").onChange({ target: { files: [{ type: "audio/test", size: 1 }] } });
    void input("checkbox").onChange({ target: { checked: true } });
  };
  const release = () => act(async () => { finish(); grant("granted"); });
  choose();
  session.scope = "other";
  await release();
  expect(storage.setItem).not.toHaveBeenCalled();
  session.scope = "test";
  choose();
  const earlier = { finish, grant };
  choose();
  await release();
  expect(storage.setItem).toHaveBeenCalledWith("test.focus.sound", "sample");
  expect(storage.setItem).toHaveBeenCalledWith("test.focus.notify", "on");
  const remove = nodes.find((n) => n.props?.children?.includes?.("移除本地提示音"));
  await act(async () => remove.props.onClick());
  expect(storage.removeItem).toHaveBeenCalledWith("test.focus.sound");
  await act(async () => { earlier.finish(); earlier.grant("denied"); });
  expect(storage.setItem).toHaveBeenCalledTimes(2);
});

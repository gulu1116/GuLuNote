import "fake-indexeddb/auto";
import { act } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import Focus from "../src/routines/Focus";
import { testRoot, walk } from "./react-host";

const { api, submit } = vi.hoisted(() => ({ api: vi.fn(), submit: vi.fn() }));
vi.mock("../src/data/session", () => ({ api, libraryScope: () => "test" }));
vi.mock("../src/routines/shared", () => ({
  useRoutine: () => ({ data: { week: { days: [] } }, submit }),
}));

let root: ReturnType<typeof testRoot>;
afterEach(async () => {
  if (root) await act(async () => root.unmount());
  vi.unstubAllGlobals();
  vi.resetAllMocks();
});

const link = { kind: "note", id: "linked", title: "星空手记" };
const manual = { kind: "task", id: "chosen", title: "留白" };

it.each(["manual", "none", "close"])(
  "a late focus link respects the picker action %s",
  async (action) => {
    vi.stubGlobal("localStorage", { getItem: () => null });
    let finish!: () => void;
    api.mockReturnValue(new Promise((resolve) => { finish = () => resolve([link]); }));
    let nodes: any[] = [];
    function Screen() {
      nodes = walk(Focus());
      return null;
    }
    root = testRoot();
    await act(async () => root.render(
      <MemoryRouter initialEntries={["/tools/focus?note=linked&mini=1"]}>
        <Screen />
      </MemoryRouter>,
    ));
    expect(api.mock.calls[0][0]).toBe("/focus/targets?target_id=linked");
    const button = (label: string) =>
      nodes.find((n) => n.type === "button" && n.props.children?.includes?.(label));
    await act(async () => button("关联任务、项目或笔记").props.onClick());
    const picker = nodes.find((n) => n.props?.pick).props;
    await act(async () => {
      if (action === "close") picker.close();
      else picker.pick(action === "manual" ? manual : null);
    });
    await act(async () => finish());
    await act(async () => button("开始专注").props.onClick());
    const target = action === "close" ? link : action === "manual" ? manual : null;
    expect(submit).toHaveBeenCalledWith({
      action: "start",
      minutes: 25,
      kind: target?.kind,
      target_id: target?.id,
    });
  },
);

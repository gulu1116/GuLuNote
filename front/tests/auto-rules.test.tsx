import { act } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { testRoot, walk } from "./react-host";
import { AutoRules } from "../src/components/AutoRules";

const rules = {
  items: [],
  ai: false,
  can_manage: true,
  automation: false,
  verified: ["p"],
};
const sectionsRequest = vi.fn();
const firstId = vi.fn(() => "a");
const folders = [
  {
    get id() {
      return firstId();
    },
    name: "甲",
    section: "work",
    parentId: null,
  },
  { id: "b", name: "乙", section: "work", parentId: "a" },
  { id: "c", name: "丙", section: "inbox", parentId: null },
];
const roots = ["work", "inbox"].map((code) => ({ code, root_folder_id: code }));
vi.mock("../src/data/context", () => ({
  useLibrary: () => ({ data: { folders } }),
}));
vi.mock("../src/data/session", () => ({
  api: async (path: string) =>
    path === "/sections"
      ? sectionsRequest()
      : path === "/providers"
        ? { items: [{ id: "u" }, { id: "p" }] }
        : { ...rules },
  connect: async () => ({ sections: roots }),
  libraryScope: () => "lib.a",
  subscribeSession: () => () => {},
  recoveryScope: () => "lib.a.1",
}));

afterEach(() => {
  vi.unstubAllGlobals();
});

it("keeps rule choices current on refresh and excludes the source and pending folders", async () => {
  rules.ai = rules.automation = false;
  sectionsRequest.mockReturnValue({ items: roots });
  const root = testRoot();
  const onEnable = vi.fn();
  let nodes: any[] = [];
  function Reader() {
    nodes = walk(AutoRules({ onEnable, saving: false }));
    return null;
  }
  const click = (name: string) =>
    act(() => nodes.find((el) => el.props?.children === name).props.onClick());
  const select = (name: string) =>
    nodes.find((el) => el.props?.["aria-label"] === "规则" + name).props;
  const choose = (name: string, value: string) =>
    act(() => select(name).onChange({ target: { value } }));
  const choices = (name: string) =>
    walk(select(name).children)
      .filter((el) => el.type === "option")
      .map((el) => el.props.children);
  const refresh = async () => {
    await act(async () => {
      window.dispatchEvent(new Event("focus"));
    });
  };
  await act(async () => root.render(<Reader />));
  await click("开启 AI 调用");
  rules.ai = true;
  await refresh();
  await click("开启自动整理");
  expect(onEnable.mock.calls).toEqual([["ai"], ["automation"]]);
  rules.automation = true;
  await refresh();
  await click("新建规则");
  expect(select("来源文件夹").value).toBe("inbox");
  expect(select("使用的 AI 服务").value).toBe("p");
  await choose("处理方式", "organize");
  expect(choices("来源文件夹")).toEqual([
    "选择来源目录",
    "工作",
    "待整理",
    "工作 / 甲",
    "工作 / 甲 / 乙",
    "待整理 / 丙",
  ]);
  await choose("来源文件夹", "b");
  expect(choices("目标文件夹")).toEqual(["选择已有目录", "工作", "工作 / 甲"]);
  await choose("来源文件夹", "work");
  expect(choices("目标文件夹")).toEqual([
    "选择已有目录",
    "工作 / 甲",
    "工作 / 甲 / 乙",
  ]);
  firstId.mockClear();
  const name = nodes.find(
    (el) => el.type === "input" && el.props.maxLength === 128,
  );
  await act(() => name.props.onChange({ target: { value: "新规则" } }));
  expect(firstId).not.toHaveBeenCalled();
  expect(sectionsRequest).not.toHaveBeenCalled();
  await act(() => root.unmount());
});

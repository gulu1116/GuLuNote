import { act } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { testRoot, walk } from "./react-host";
import { useTaskWindow } from "../src/components/TaskWindow";

const api = vi.hoisted(() => vi.fn());
const scope = { library_id: "A", library_epoch: "1" };
const data = { preferences: { timezone: "UTC" }, taskScope: scope, tasks: [] };
vi.mock("../src/data/context", () => ({
  useLibrary: () => ({ mode: "api", data }),
}));
vi.mock("../src/data/session", () => ({ api, libraryScope: () => "A.1" }));

afterEach(() => {
  vi.unstubAllGlobals();
  vi.resetAllMocks();
});

it("reloads expanded task pages in order and rejects later pages from another epoch", async () => {
  const root = testRoot();
  let current!: ReturnType<typeof useTaskWindow>;
  function Reader() {
    current = useTaskWindow(
      "long",
      "2026-12-31",
      " 拍照 ",
      "high",
      true,
      false,
    );
    return null;
  }
  const page = (id: string, next?: string, total = 3, epoch = "1") => ({
    items: [{ ...scope, library_epoch: epoch, id, note_ids: [] }],
    next_cursor: next,
    total,
  });
  const ids = () => current.result?.items.map((x) => x.id);
  const render = () =>
    act(async () => {
      data.tasks = [];
      root.render(<Reader />);
    });
  const loadMore = () =>
    act(async () =>
      walk(current.controls)
        .find((n) => n.type === "button")
        .props.onClick(),
    );
  api
    .mockResolvedValueOnce(page("1", "a+b"))
    .mockResolvedValueOnce(page("2", "cursor"));
  await render();
  expect(ids()).toEqual(["1"]);
  await loadMore();
  expect(ids()).toEqual(["1", "2"]);
  expect(api.mock.calls[1][0]).toBe(
    "/tasks?view=none&anchor_date=2026-12-31&q=%E6%8B%8D%E7%85%A7&limit=100&completed=false&priority=high&cursor=a%2Bb",
  );
  api
    .mockResolvedValueOnce(page("3", "other", 10))
    .mockResolvedValueOnce(page("4", "next", 9));
  await render();
  expect(ids()).toEqual(["3", "4"]);
  expect(current.result).toMatchObject({ total: 10, next: "next" });
  api
    .mockResolvedValueOnce(page("5", "foreign"))
    .mockResolvedValueOnce(page("6", undefined, 3, "2"));
  await render();
  expect(ids()).toEqual(["3", "4"]);
  expect(walk(current.controls)).toContain("知识库已变化，请刷新后再试。");
  api
    .mockRejectedValueOnce({ status: 409 })
    .mockResolvedValueOnce(page("7", undefined, 1));
  await act(async () =>
    walk(current.controls)
      .find((n) => n.props?.children?.includes?.("，加载更多"))
      .props.onClick(),
  );
  expect(ids()).toEqual(["7"]);
  expect(api.mock.calls.at(-2)![0]).toContain("cursor=next");
  expect(api.mock.calls.at(-1)![0]).not.toContain("cursor=");
  act(() => root.unmount());
});

it("ignores superseded task responses even when an old request fails after the next one succeeded", async () => {
  const root = testRoot();
  let current!: ReturnType<typeof useTaskWindow>;
  function Reader({ q }: { q: string }) {
    current = useTaskWindow("all", "2026-03-01", q, "", true, true);
    return null;
  }
  let reject!: (reason: Error) => void, resolve!: (page: unknown) => void;
  const page = (id: string) => ({
    items: [{ ...scope, id, note_ids: [] }],
    total: 1,
  });
  api
    .mockReturnValueOnce(
      new Promise((_, r) => {
        reject = r;
      }),
    )
    .mockReturnValueOnce(
      new Promise((r) => {
        resolve = r;
      }),
    )
    .mockResolvedValueOnce(page("latest"));
  for (const q of ["a", "ab", "abc"])
    await act(async () => root.render(<Reader q={q} />));
  await act(async () => {
    resolve(page("stale"));
    reject(Error("old error"));
  });
  expect(current.result?.items.map((x) => x.id)).toEqual(["latest"]);
  const status = walk(current.controls);
  expect(status).not.toContain("old error");
  expect(status).not.toContain("正在更新…");
  expect(api).toHaveBeenCalledTimes(3);
  act(() => root.unmount());
});

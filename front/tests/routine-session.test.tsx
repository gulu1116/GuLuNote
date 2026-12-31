import { act } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { useRoutine } from "../src/routines/shared";
import { testRoot } from "./react-host";

const client = vi.hoisted(() => ({
  api: vi.fn(),
  write: vi.fn(),
  library: "first.a",
}));
vi.mock("../src/data/session", () => ({
  api: client.api, write: client.write,
  libraryScope: () => client.library,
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

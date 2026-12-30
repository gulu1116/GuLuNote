import "fake-indexeddb/auto";
import { act } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import Reports from "../src/pages/Reports";
import { testRoot, walk } from "./react-host";

const session = vi.hoisted(() => ({
  library: "one.a", enabled: true, api: vi.fn(), listeners: new Set<() => void>(),
}));
vi.mock("../src/data/session", () => ({
  api: session.api,
  capabilities: () => ({ reports_enabled: session.enabled }),
  libraryScope: () => session.library,
  subscribeSession: (fn: () => void) => {
    session.listeners.add(fn);
    return () => { session.listeners.delete(fn); };
  },
}));
vi.mock("../src/data/context", () => ({
  useLibrary: () => ({ data: { preferences: { timezone: "UTC" } } }),
}));
vi.mock("../src/hooks/library-day", () => ({ useLibraryDay: () => "2026-03-07" }));

afterEach(() => { vi.unstubAllGlobals(); });

it.each(["all", "time"])("binds %s reports and delayed responses to the open library and epoch", async (tab) => {
  const root = testRoot();
  const seen: (string | undefined)[] = [];
  function Page() {
    const view = walk(Reports());
    seen.push(view.find((e) => e?.props?.title?.startsWith?.("UTC · 快照"))?.props.title);
    return null;
  }
  const requests: { signal: AbortSignal; finish: () => void }[] = [];
  session.api.mockImplementation((_path, { signal }) => new Promise((resolve) => {
    const version = session.library;
    requests.push({ signal, finish: () => resolve({
      start: "2026-03-01", end: "2026-03-07", timezone: "UTC", as_of: "2026-03-07T01:00:00Z",
      version, unavailable: 0, groups: {}, time: {},
    }) });
  }));
  async function switchTo(library: string, enabled = true) {
    seen.length = 0;
    await act(async () => {
      session.library = library;
      session.enabled = enabled;
      for (const update of session.listeners) update();
    });
  }
  try {
    session.library = "one.a";
    session.enabled = true;
    await act(async () => root.render(
      <MemoryRouter initialEntries={["/reports?tab=" + tab]}><Page /></MemoryRouter>,
    ));
    await act(async () => requests[0].finish());
    expect(seen.at(-1)).toBe("UTC · 快照 one.a");
    await switchTo("one.a");
    expect(requests).toHaveLength(1);
    await switchTo("two.a");
    expect(requests).toHaveLength(2);
    expect(seen.filter(Boolean)).toEqual([]);
    await switchTo("two.b");
    expect(requests).toHaveLength(3);
    expect(requests[1].signal.aborted).toBe(true);
    await act(async () => requests[2].finish());
    await act(async () => requests[1].finish());
    expect(seen.at(-1)).toBe("UTC · 快照 two.b");
    await switchTo("two.b", false);
    expect(seen.filter(Boolean)).toEqual([]);
    expect(requests).toHaveLength(3);
    await switchTo("two.b");
    expect(seen.filter(Boolean)).toEqual([]);
    expect(requests).toHaveLength(4);
    await act(async () => requests[3].finish());
    expect(seen.at(-1)).toBe("UTC · 快照 two.b");
  } finally {
    await act(async () => root.unmount());
  }
  expect(session.listeners.size).toBe(0);
});

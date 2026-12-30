import "fake-indexeddb/auto";
import { act } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ErrorMessage } from "../src/components/Primitives";
import { PdfSources } from "../src/components/QuestionSources";
import { testRoot, walk } from "./react-host";

const session = vi.hoisted(() => ({
  access: "first",
  listeners: new Set<() => void>(),
}));
const { api, write } = vi.hoisted(() => ({ api: vi.fn(), write: vi.fn() }));
vi.mock("../src/data/session", () => ({
  api, write, recoveryScope: () => session.access,
  subscribeSession: (update: () => void) => {
    session.listeners.add(update);
    return () => session.listeners.delete(update);
  },
}));

let root: ReturnType<typeof testRoot>;
let nodes: ReturnType<typeof walk>;
function Picker({ ids }: { ids: string[] }) {
  const assets = ids.map((id) => ({
    id, name: id + ".pdf", noteId: "n", type: "application/pdf", size: 10, createdAt: "2026-01-01",
  }));
  nodes = walk(PdfSources({ assets, selected: [], disabled: false, onChange: vi.fn() }));
  return null;
}

const render = (...ids: string[]) => act(async () => root.render(<Picker ids={ids} />));
const input = () => nodes.find((n) => n.type === "input").props;
const message = () => nodes.find((n) => n.type === ErrorMessage).props.message;
const start = () => act(async () => {
  void nodes.find((n) => n.type === "button").props.onClick();
});
const pdfState = (asset_id: string, state = "ready") => ({ asset_id, state, coverage: {} });

function delayed() {
  let resolve!: (result: unknown) => void;
  let reject!: (reason: Error) => void;
  const promise = new Promise((ok, fail) => { resolve = ok; reject = fail; });
  return { promise, resolve, reject };
}

beforeEach(() => {
  vi.useFakeTimers();
  session.access = "first";
  root = testRoot();
  api.mockReset().mockResolvedValue({ items: [] });
  write.mockReset().mockResolvedValue({});
});
afterEach(async () => {
  await act(async () => root.unmount());
  vi.useRealTimers();
  vi.unstubAllGlobals();
  expect(session.listeners.size).toBe(0);
});

it.each(["status", "error"])("keeps a newly ready PDF when an older poll returns %s", async (kind) => {
  const pending = pdfState("b", "pending");
  const initial = { items: [pdfState("a", "running"), pending] };
  api.mockResolvedValue(initial);
  await render("a", "b");
  const late = delayed();
  api.mockReturnValueOnce(late.promise).mockResolvedValue({ items: [pdfState("a"), pending] });
  await act(async () => vi.advanceTimersByTimeAsync(4000));
  expect(input().disabled).toBe(false);
  await act(async () => {
    if (kind === "status") late.resolve(initial);
    else late.reject(Error("older request"));
  });
  expect(input().disabled).toBe(false);
  expect(message()).toBe("");
});

it.each(["status", "error"])("discards a manual refresh %s after switching PDFs", async (kind) => {
  await render("a");
  const late = delayed();
  api.mockImplementation((path) => path.endsWith("=a")
    ? late.promise
    : Promise.resolve({ items: [pdfState("b")] }));
  await start();
  await render("b");
  expect(input().disabled).toBe(false);
  api.mockReturnValue(new Promise(() => {}));
  await act(async () => {
    if (kind === "status") late.resolve({ items: [pdfState("a")] });
    else late.reject(Error("old selection"));
  });
  expect(input().disabled).toBe(false);
  expect(message()).toBe("");
  expect(write).toHaveBeenCalledExactlyOnceWith("/assets/a/ai-text");
});

it.each(["ok", "failed"])("settles a late %s write without rereading an old selection", async (result) => {
  await render("a");
  const writeResult = delayed();
  write.mockReturnValue(writeResult.promise);
  await start();
  api.mockResolvedValue({ items: [pdfState("b")] });
  await render("b");
  api.mockClear();
  await act(async () => {
    if (result === "ok") writeResult.resolve({});
    else writeResult.reject(Error("old write"));
  });
  expect(api).not.toHaveBeenCalledWith("/ai/documents?asset_ids=a");
  expect(input().disabled).toBe(false);
  expect(message()).toBe("");
  expect(write).toHaveBeenCalledTimes(1);
});

it("shows a valid earlier progress update while the next poll is outstanding", async () => {
  const other = pdfState("b", "running");
  api.mockResolvedValue({ items: [pdfState("a", "pending"), other] });
  await render("a", "b");
  const early = delayed();
  api.mockReturnValueOnce(early.promise).mockReturnValue(new Promise(() => {}));
  await act(async () => vi.advanceTimersByTimeAsync(4000));
  expect(input().disabled).toBe(true);
  await act(async () => early.resolve({ items: [pdfState("a"), other] }));
  expect(input().disabled).toBe(false);
});

it("keeps the current write error and allows a retry", async () => {
  await render("a");
  write.mockRejectedValueOnce(Error("retry"));
  await start();
  expect(message()).toBe("retry");
  api.mockResolvedValue({ items: [pdfState("a")] });
  await start();
  expect(message()).toBe("");
  expect(input().disabled).toBe(false);
  expect(write).toHaveBeenCalledTimes(2);
});

it("rejects an outdated write failure even after switching back to the same PDFs", async () => {
  await render("a");
  const pending = delayed();
  write.mockReturnValue(pending.promise);
  await start();
  await render("b");
  await render("a");
  await act(async () => pending.reject(Error("old failure")));
  expect(message()).toBe("");
});
it("refreshes the same file IDs across authorization changes without showing prior readiness", async () => {
  api.mockResolvedValue({ items: [pdfState("a")] });
  await render("a");
  expect(input().disabled).toBe(false);
  api.mockReturnValue(new Promise(() => {}));
  session.access = "second";
  await render("a");
  expect(api).toHaveBeenCalledTimes(2);
  expect(input().disabled).toBe(true);
});

it("does not start extraction from a control rendered for the previous library", async () => {
  await render("a");
  session.access = "restored";
  await start();
  expect(write).not.toHaveBeenCalled();
});

it("ignores a ready response if the library changed before rendering again", async () => {
  const late = delayed();
  api.mockReturnValue(late.promise);
  await render("a");
  session.access = "restored";
  await act(async () => late.resolve({ items: [pdfState("a")] }));
  expect(input().disabled).toBe(true);
});

it("keeps a failed extraction attached to its file selection", async () => {
  await render("a");
  write.mockRejectedValueOnce(Error("first file failed"));
  await start();
  expect(message()).toBe("first file failed");
  await render("b");
  expect(message()).toBe("");
});

it("responds to a changed session with no parent rerender or outstanding poll", async () => {
  const inform = () => act(async () => {
    for (const update of session.listeners) update();
  });
  api.mockResolvedValue({ items: [pdfState("a")] });
  await render("a");
  expect(input().disabled).toBe(false);
  await inform();
  expect(api).toHaveBeenCalledTimes(1);
  const next = delayed();
  api.mockReturnValueOnce(next.promise);
  session.access = "updated";
  await inform();
  expect(input().disabled).toBe(true);
  expect(api).toHaveBeenCalledTimes(2);
  await act(async () => next.resolve({ items: [pdfState("a")] }));
  expect(input().disabled).toBe(false);
  expect(write).not.toHaveBeenCalled();
});

it("keeps observing an unchanged file selection when permission changes mid-poll", async () => {
  api.mockResolvedValue({ items: [pdfState("a", "running")] });
  await render("a");
  api.mockResolvedValue({ items: [pdfState("a")] });
  session.access = "updated";
  await act(async () => {
    for (const update of session.listeners) update();
  });
  expect(input().disabled).toBe(false);
  api.mockClear();
  await act(async () => vi.advanceTimersByTimeAsync(4000));
  expect(api).not.toHaveBeenCalled();
});

it("keeps retrying PDFs on the two-second clock and drops the clock when cleared", async () => {
  api.mockResolvedValue({ items: [pdfState("a", "retry_wait")] });
  await render("a");
  api.mockClear();
  await act(async () => vi.advanceTimersByTimeAsync(1999));
  expect(api).not.toHaveBeenCalled();
  await act(async () => vi.advanceTimersByTimeAsync(1));
  expect(api).toHaveBeenCalledExactlyOnceWith("/ai/documents?asset_ids=a");
  await render();
  await act(async () => vi.advanceTimersByTimeAsync(6000));
  expect(api).toHaveBeenCalledTimes(1);
});

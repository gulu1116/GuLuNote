import "fake-indexeddb/auto";
import { act } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ProviderSettings } from "../src/components/ServerSettings";
import { testRoot, walk } from "./react-host";

const session = vi.hoisted(() => ({
  access: "one.a.1",
  updates: new Set<() => void>(),
  write: vi.fn(),
  lookup: vi.fn(),
  dirty: vi.fn(),
}));
vi.mock("../src/data/session", () => ({
  connect: async () => ({ capabilities: { management: true } }),
  api: async () => session.lookup() ?? ({
    items: [{
      id: "service", display_name: session.access, kind: "mock",
      revision: "1", parameters_json: {}, key_configured: true,
    }],
  }),
  write: session.write,
  recoveryScope: () => session.access,
  subscribeSession: (update: () => void) => {
    session.updates.add(update);
    return () => { session.updates.delete(update); };
  },
}));
vi.mock("react-router-dom", () => ({
  useSearchParams: () => [new URLSearchParams()],
  useNavigate: () => vi.fn(),
}));

let root: ReturnType<typeof testRoot>;
let nodes: any[];
function Panel({ view }: { view: any }) {
  nodes = walk(view.type(view.props));
  return null;
}
function Settings() {
  const view = ProviderSettings({
    enabled: true, saving: false, onEnable: vi.fn(), onDirtyChange: session.dirty,
  });
  if (typeof view.type === "function") return <Panel key={view.key} view={view} />;
  nodes = walk(view);
  return null;
}
const field = () => nodes.find((n) => n.props?.["aria-label"] === "API Key")?.props;
const switchTo = (access: string) =>
  act(async () => {
    session.access = access;
    for (const update of session.updates) update();
  });
const submit = () =>
  act(async () => {
    nodes.find((n) => n.type === "form").props.onSubmit({ preventDefault() {} });
  });
beforeEach(async () => {
  session.access = "one.a.1";
  session.write.mockReset();
  session.lookup.mockReset();
  vi.stubGlobal("localStorage", { getItem: () => null, setItem: vi.fn() });
  root = testRoot();
  await act(async () => root.render(<Settings />));
  await act(async () => {
    nodes.find((n) => n.type === "button" && walk(n).includes("添加 API 服务")).props.onClick();
  });
  await act(async () => field().onChange({ target: { value: "synthetic" } }));
});
afterEach(async () => {
  await act(async () => root.unmount());
  vi.unstubAllGlobals();
});

it.each(["two.a.1", "one.b.1", "one.a.2"])(
  "keeps unsaved provider fields private while visiting %s",
  async (next) => {
    await switchTo(next);
    expect(field()).toBeUndefined();
    expect(session.dirty).toHaveBeenLastCalledWith(false);
    await switchTo("one.a.1");
    expect(field().value).toBe("synthetic");
    expect(session.dirty).toHaveBeenLastCalledWith(true);
  },
);

it("does not continue a configuration write into another access or create it twice", async () => {
  let release!: () => void;
  const row = { id: "service", revision: "1" };
  session.write.mockResolvedValue(row).mockImplementationOnce(() =>
    new Promise((resolve) => { release = () => resolve(row); }),
  );
  await submit();
  await switchTo("two.a.1");
  await switchTo("one.a.1");
  await act(async () => release());
  expect(session.write).toHaveBeenCalledTimes(1);
  expect(field().value).toBe("synthetic");
  await submit();
  expect(session.write.mock.calls.map(([url]) => url)).toEqual([
    "/providers", "/providers/service", "/providers/service/credentials",
  ]);
  expect(field()).toBeUndefined();
});

it.each(["configuration", "credentials"])(
  "keeps edits made while saving the earlier %s",
  async (stage) => {
    let finish!: () => void;
    const reply = { id: "service", revision: "1" };
    session.write.mockImplementation(async (path: string) => {
      if ((stage === "configuration") === (path === "/providers"))
        await new Promise<void>((resolve) => { finish = resolve; });
      return reply;
    });
    await submit();
    await act(async () => field().onChange({ target: { value: "new-placeholder" } }));
    await act(async () => finish());
    expect(session.write).toHaveBeenCalledTimes(2);
    expect(field()?.value).toBe("new-placeholder");
    expect(session.dirty).toHaveBeenLastCalledWith(true);
    session.write.mockResolvedValue(reply);
    await submit();
    expect(session.write.mock.calls.map(([url]) => url)).toEqual([
      "/providers", "/providers/service/credentials", "/providers/service", "/providers/service/credentials",
    ]);
    expect(field()).toBeUndefined();
  },
);

it("retains a renamed draft without replaying an acknowledged credential", async () => {
  let finish!: () => void;
  const reply = { id: "service", revision: "1" };
  session.write.mockResolvedValue(reply).mockImplementationOnce(() =>
    new Promise((resolve) => { finish = () => resolve(reply); }),
  );
  const name = () => nodes.find((n) => n.props?.["aria-label"] === "服务名称")?.props;
  await submit();
  await act(async () => name().onChange({ target: { value: "next" } }));
  await act(async () => finish());
  expect(name()?.value).toBe("next");
  expect(field()?.value).toBe("");
  await submit();
  expect(session.write.mock.calls.map(([url]) => url)).toEqual([
    "/providers", "/providers/service/credentials", "/providers/service",
  ]);
});

it.each([true, false])("never recreates a service after its refresh fails (available %s)", async (available) => {
  const created = { id: "created", revision: "1" };
  session.write.mockResolvedValue(created)
    .mockResolvedValueOnce(created)
    .mockRejectedValueOnce(Error("credential write failed"));
  session.lookup.mockRejectedValueOnce(Error("refresh failed")).mockResolvedValue({
    items: available ? [{
      ...created, kind: "mock", display_name: "created", parameters_json: {},
    }] : [],
  });
  await submit();
  expect(field().value).toBe("synthetic");
  await submit();
  expect(session.write.mock.calls.map(([path]) => path)).toEqual([
    "/providers", "/providers/created/credentials",
    ...(available ? ["/providers/created", "/providers/created/credentials"] : []),
  ]);
  if (available) expect(field()).toBeUndefined();
  else expect(field().value).toBe("synthetic");
});

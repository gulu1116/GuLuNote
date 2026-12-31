import "fake-indexeddb/auto";
import { act } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { testRoot, walk } from "./react-host";
import { ArchiveImport } from "../src/components/ArchiveImport";
import { DirectoryTransfer } from "../src/components/DirectoryTransfer";
import { ErrorMessage } from "../src/components/Primitives";
import { recoveryScope, restoreSession } from "../src/data/session";

const calls = vi.hoisted(() => ({
  write: vi.fn(),
  commit: vi.fn(),
  export: vi.fn(),
  save: vi.fn(),
}));
vi.mock("../src/data/context", () => ({
  useLibrary: () => ({
    data: { folders: [] },
    reload: async () => {},
    notify: vi.fn(),
  }),
}));
vi.mock("../src/data/repository", () => ({ demoMode: false }));
vi.mock("../src/data/session", async (load) => ({
  ...(await load<typeof import("../src/data/session")>()),
  api: async () => ({ items: [{ code: "work", root_folder_id: "root" }] }),
  write: calls.write,
}));
vi.mock("../src/data/requests", () => ({ writeRecoverable: calls.commit }));
vi.mock("../src/data/jobs", () => ({ exportServer: calls.export }));
vi.mock("../src/data/pending-editor", () => ({
  savePendingEditors: calls.save,
}));

const scope = {
  library_id: "a",
  library_epoch: "original",
  authorization_version: "1",
};
afterEach(() => {
  restoreSession(undefined);
  vi.unstubAllGlobals();
  vi.resetAllMocks();
});

it.each(["import", "export"] as const)(
  "keeps the directory %s in its opening library across an async step",
  async (mode) => {
    const root = testRoot();
    let nodes: any[] = [];
    function Reader() {
      nodes = walk(
        DirectoryTransfer({
          section: "work",
          folderId: null,
          mode,
          onClose: vi.fn(),
        }),
      );
      return null;
    }
    const action = () =>
      nodes.find(
        (n) =>
          n.type === "button" &&
          n.props.children ===
            (mode === "import" ? "确认导入" : "导出目录 ZIP"),
      ).props;
    const submit = () =>
      act(async () => {
        expect(action().disabled).toBeFalsy();
        await action().onClick();
      });
    const sent = () => calls.write.mock.calls.map(([, data]) => data.markdown);
    const change = () => restoreSession({ ...scope, library_epoch: "other" });
    restoreSession(scope);
    try {
      await act(async () => root.render(<Reader />));
      if (mode === "import") {
        const files = ["one", "two"].map((v) => new File([v], v + ".md"));
        await act(async () => {
          const input = nodes.find(
            (n) => n.type === "input" && n.props.type === "file",
          );
          await input.props.onChange({ target: { files } });
        });
        calls.write.mockImplementationOnce(async () => {
          change();
          return {};
        });
        calls.write.mockResolvedValue({});
      } else {
        calls.save.mockImplementationOnce(change);
      }
      await submit();
      expect(sent()).toEqual(mode === "import" ? ["one"] : []);
      expect(calls.export).not.toHaveBeenCalled();
      expect(
        nodes.find((n) => n.type === ErrorMessage).props.message,
      ).toContain("权限已变化");
      restoreSession(scope);
      await submit();
      expect(sent()).toEqual(mode === "import" ? ["one", "two"] : []);
      expect(calls.export).toHaveBeenCalledTimes(Number(mode === "export"));
    } finally {
      act(() => root.unmount());
    }
  },
);

it("checks the directory access after reading an archive and before applying its preview", async () => {
  const root = testRoot();
  restoreSession(scope);
  const props = { target: "root", access: recoveryScope(), onBusy: vi.fn() };
  let nodes: any[] = [];
  let finish!: () => void;
  vi.stubGlobal(
    "FileReader",
    class {
      result = "data:application/zip;base64,eA==";
      onload!: () => void;
      readAsDataURL() {
        finish = () => this.onload();
      }
    },
  );
  function Reader() {
    nodes = walk(ArchiveImport(props));
    return null;
  }
  const pick = () =>
    act(() => {
      const input = nodes.find((n) => n.type === "input");
      input.props.onChange({ target: { files: [new File(["x"], "x.zip")] } });
    });
  const accept = () =>
    nodes.find((n) => n.type === "button" && n.props.children === "确认导入");
  const change = () => restoreSession({ ...scope, authorization_version: "2" });
  calls.write.mockResolvedValue({
    notes: [{ path: "x", title: "x" }],
    transfer_id: "t",
    preview_token: "p",
  });
  calls.commit.mockResolvedValue({ imported: ["x"], skipped: [] });
  try {
    await act(async () => root.render(<Reader />));
    pick();
    change();
    await act(async () => finish());
    expect(calls.write).not.toHaveBeenCalled();
    restoreSession(scope);
    pick();
    await act(async () => finish());
    expect(calls.write).toHaveBeenCalledTimes(1);
    change();
    await act(async () => accept().props.onClick());
    expect(calls.commit).not.toHaveBeenCalled();
    restoreSession(scope);
    await act(async () => accept().props.onClick());
    expect(calls.commit).toHaveBeenCalledTimes(1);
    expect(accept()).toBeUndefined();
  } finally {
    act(() => root.unmount());
  }
});

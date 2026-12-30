import "fake-indexeddb/auto";
import { act } from "react";
import { expect, it, vi } from "vitest";
import { CreateTask, Timing, newTask } from "../src/components/Timing";
import { testRoot, walk } from "./react-host";

const { runTask, flags } = vi.hoisted(() => ({
  runTask: vi.fn(),
  flags: { reminders_enabled: false },
}));
vi.mock("../src/data/session", () => ({ capabilities: () => flags }));
vi.mock("../src/data/context", () => ({
  useLibrary: () => ({ data: { taskScope: "scope" }, runTask }),
}));

it("回车仍检查标题、排期与最新提醒开关，提交时保留原有任务范围", async () => {
  const root = testRoot();
  const close = vi.fn();
  let view: ReturnType<typeof CreateTask>;
  const initial = {
    ...newTask("　 任务  名 "),
    reminders: [{ anchor: "fixed" as const, minutes: 0 }],
  };
  function Form() {
    view = CreateTask({ initial, close });
    return null;
  }
  const field = () => walk(view).find((e) => e?.type === "input");
  const send = () =>
    field().props.onKeyDown({
      key: "Enter",
      nativeEvent: {},
      preventDefault: vi.fn(),
    });
  try {
    await act(async () => root.render(<Form />));
    expect(view!.props.footer.props.disabled).toBe(false);
    await act(async () =>
      field().props.onKeyDown({
        key: "Enter",
        nativeEvent: { isComposing: true },
      }),
    );
    expect(runTask).not.toHaveBeenCalled();
    flags.reminders_enabled = true;
    await act(async () => send());
    expect(runTask).not.toHaveBeenCalled();
    flags.reminders_enabled = false;
    const title = (value: string) =>
      field().props.onChange({ target: { value } });
    await act(async () => title("  "));
    await act(async () => send());
    expect(runTask).not.toHaveBeenCalled();
    const timing = () => walk(view).find((e) => e?.type === Timing);
    await act(async () =>
      timing().props.set({ ...initial, taskType: "schedule" }),
    );
    expect(view!.props.footer.props.disabled).toBe(true);
    await act(async () => send());
    expect(runTask).not.toHaveBeenCalled();
    await act(async () => timing().props.set(initial));
    await act(async () => send());
    expect(runTask).toHaveBeenCalledWith({
      type: "task.create",
      task: { ...initial, title: "任务  名" },
      scope: "scope",
    });
    expect(close).toHaveBeenCalledWith(true);
  } finally {
    await act(async () => root.unmount());
    vi.unstubAllGlobals();
  }
});

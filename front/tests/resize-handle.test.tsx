import { act } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { ResizeHandle, usePanelWidth } from "../src/components/ResizeHandle";
import { testRoot } from "./react-host";

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it("keeps a single drag active until cancellation and respects a narrower viewport", async () => {
  const storage = { getItem: () => "380", setItem: vi.fn() };
  vi.stubGlobal("localStorage", storage);
  const classList = { add: vi.fn(), remove: vi.fn() };
  const root = testRoot({ body: { classList } });
  const listen = vi.spyOn(window, "addEventListener");
  let handle: ReturnType<typeof ResizeHandle>;
  function Preview({ max }: { max: number }) {
    const [, props] = usePanelWidth("preview", 380, 240, max);
    handle = ResizeHandle({
      ...props,
      label: "调整",
      reverse: true,
      reset: 320,
    });
    return null;
  }
  const draw = (max: number) => act(() => root.render(<Preview max={max} />));
  const move = (clientX: number) =>
    act(() => {
      window.dispatchEvent(
        Object.assign(new Event("pointermove"), { clientX }),
      );
    });
  const width = () => handle.props["aria-valuenow"];
  await draw(600);
  expect(width()).toBe(380);
  await act(() =>
    handle.props.onPointerDown({
      button: 0,
      clientX: 100,
      preventDefault: vi.fn(),
    }),
  );
  await move(120);
  expect(width()).toBe(360);
  await move(180);
  expect(width()).toBe(300);
  await act(() => {
    window.dispatchEvent(new Event("pointercancel"));
  });
  await move(300);
  expect(width()).toBe(300);
  expect(classList.remove).toHaveBeenCalledWith("resizing");
  expect(
    listen.mock.calls.filter(([type]) => type === "pointermove"),
  ).toHaveLength(1);

  await draw(280);
  expect(width()).toBe(280);
  expect(storage.setItem).toHaveBeenLastCalledWith(
    "gulunote.width.preview",
    "300",
  );
  await act(() => handle.props.onDoubleClick());
  expect(storage.setItem).toHaveBeenLastCalledWith(
    "gulunote.width.preview",
    "280",
  );
  await draw(600);
  storage.setItem.mockImplementation(() => {
    throw Error("unavailable");
  });
  await act(() => handle.props.onDoubleClick());
  expect(width()).toBe(320);
  await act(() => root.unmount());
});

import { afterEach, expect, it, vi } from "vitest";
import { isModuleLoadFailure, recoverPage } from "../src/lib/module-recovery";

afterEach(() => vi.unstubAllGlobals());

it.each([
  "Failed to fetch dynamically imported module: /assets/Editor-old.js",
  "error loading dynamically imported module: /assets/Editor-old.js",
  "Importing a module script failed.",
  "Unable to preload CSS for /assets/Editor-old.css",
])("识别浏览器的模块加载失败 %s", (message) => {
  expect(isModuleLoadFailure(new TypeError(message))).toBe(true);
  expect(isModuleLoadFailure(new Error("Failed to fetch"))).toBe(false);
});

function fixture() {
  const reload = vi.fn();
  const store = new Map<string, string>();
  vi.stubGlobal("location", {
    origin: "https://notes.example",
    pathname: "/notes/one",
    reload,
  });
  vi.stubGlobal("sessionStorage", {
    getItem: store.get.bind(store),
    setItem: store.set.bind(store),
  });
  vi.stubGlobal("navigator", { onLine: true });
  const fetch = vi.fn(
    async () =>
      new Response("<html></html>", {
        headers: { "content-type": "text/html" },
      }),
  );
  vi.stubGlobal("fetch", fetch);
  return { reload, fetch };
}

it("同一笔记加载失败只自动重试一次", async () => {
  const { reload, fetch } = fixture();
  const { signal } = new AbortController();
  await recoverPage(signal);
  await recoverPage(signal);
  expect(fetch).toHaveBeenCalledTimes(1);
  expect(reload).toHaveBeenCalledTimes(1);
});

it("仅重新请求最近失败的本站预加载资源，旧资源已移除时仍能换版", async () => {
  const { reload, fetch } = fixture();
  const asset = "https://notes.example/assets/Editor-old.js";
  const resource = { initiatorType: "link", decodedBodySize: 0, name: asset };
  vi.stubGlobal("performance", {
    getEntriesByType: () => [
      { ...resource, name: "https://notes.example/assets/earlier.css" },
      resource,
      { ...resource, name: "https://other.example/assets/ignored.js" },
      { ...resource, name: "https://notes.example/api/ignored.js" },
      { ...resource, name: "https://notes.example/assets/image.png" },
      { ...resource, name: asset + ".css", decodedBodySize: 123 },
      { ...resource, name: asset + ".js", initiatorType: "fetch" },
    ],
  });
  fetch.mockResolvedValueOnce(
    new Response("<html></html>", { headers: { "content-type": "text/html" } }),
  );
  fetch.mockRejectedValueOnce(new TypeError("retired"));
  const { signal } = new AbortController();
  await recoverPage(signal);
  expect(fetch).toHaveBeenCalledTimes(2);
  expect(fetch).toHaveBeenLastCalledWith(asset, {
    cache: "reload",
    mode: "same-origin",
    signal,
  });
  expect(reload).toHaveBeenCalledOnce();
});

it("离线、页面已切换、服务不可用或缺少存储时不自动刷新", async () => {
  const { reload, fetch } = fixture();
  const controller = new AbortController();
  vi.stubGlobal("navigator", { onLine: false });
  await recoverPage(controller.signal);
  expect(fetch).not.toHaveBeenCalled();
  vi.stubGlobal("navigator", { onLine: true });
  fetch.mockResolvedValueOnce(new Response("service offline", { status: 503 }));
  await recoverPage(controller.signal);
  const pending = recoverPage(controller.signal);
  controller.abort();
  await pending;
  vi.stubGlobal("sessionStorage", undefined);
  await recoverPage(new AbortController().signal);
  expect(reload).not.toHaveBeenCalled();
});

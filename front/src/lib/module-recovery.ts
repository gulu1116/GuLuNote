// A tab opened before a deployment may ask for a retired, content-hashed chunk.
export function isModuleLoadFailure(error: unknown) {
  return (
    error instanceof Error &&
    /failed to fetch dynamically imported module|error loading dynamically imported module|importing a module script failed|unable to preload css for/i.test(
      error.message,
    )
  );
}

const retryKey = "gulunote.module-recovery";

// WebKit can reuse a failed module preload even across reloads. Revalidate
// just the most recent empty script/style preload from this app's assets.
async function refreshFailedPreload(signal: AbortSignal) {
  const resources = performance.getEntriesByType?.("resource") ?? [];
  const failed = (resources as PerformanceResourceTiming[])
    .reverse()
    .find(
      (r) =>
        r.initiatorType === "link" &&
        r.decodedBodySize === 0 &&
        r.name.startsWith(location.origin + "/assets/") &&
        /\.(js|css)$/.test(r.name),
    );
  if (failed) {
    await fetch(failed.name, { cache: "reload", mode: "same-origin", signal });
  }
}

export async function recoverPage(signal: AbortSignal) {
  if (!navigator.onLine) return;
  try {
    const previous = JSON.parse(sessionStorage.getItem(retryKey) || "null");
    if (
      previous?.path === location.pathname &&
      Date.now() - previous.time < 60000
    )
      return;
    // Do not replace the working offline shell with a network error page.
    const page = await fetch("/index.html", { cache: "no-store", signal });
    if (
      !page.ok ||
      !page.headers.get("content-type")?.includes("text/html") ||
      signal.aborted
    )
      return;
    // A new release may already have removed the old hash.
    await refreshFailedPreload(signal).catch(() => {});
    if (signal.aborted) return;
    sessionStorage.setItem(
      retryKey,
      JSON.stringify({ path: location.pathname, time: Date.now() }),
    );
    location.reload();
  } catch {
    // No network or session storage. The route still offers a manual retry.
  }
}

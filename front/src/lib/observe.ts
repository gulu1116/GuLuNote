export type RefreshEvent =
  | "online"
  | "focus"
  | "visibilitychange"
  | "storage"
  | `gulunote:${string}`;

function target(event: RefreshEvent): EventTarget {
  return event === "visibilitychange" ? document : window;
}

export function watchRefresh(
  refresh: () => void,
  events: readonly RefreshEvent[],
  interval?: number,
) {
  const timer = interval === undefined ? undefined : setInterval(refresh, interval);
  for (const name of events) target(name).addEventListener(name, refresh);
  return () => {
    if (timer !== undefined) clearInterval(timer);
    for (const name of events) target(name).removeEventListener(name, refresh);
  };
}

// For a single request owned by a React effect. Cleanup drops late results,
// including failures thrown while interpreting a successful response.
export function observeResult<T>(
  request: Promise<T>,
  apply: (result: T) => void | Promise<void>,
  fail: (error: Error) => void,
  { controller, settled }: {
    controller?: AbortController;
    settled?: () => void;
  } = {},
) {
  let active = true;
  const handled = request
    .then((result) => {
      if (active) return apply(result);
    })
    .catch((error) => {
      if (active) fail(error);
    });
  if (settled)
    void handled.finally(() => {
      if (active) settled();
    });
  return () => {
    active = false;
    controller?.abort();
  };
}

// Wait even for a zero delay. Rapid changes can cancel the timer before
// allocating a controller or starting a request.
export function observeAfter<T>(
  delay: number,
  load: (signal: AbortSignal) => Promise<T>,
  apply: (result: T) => void,
  fail: (error: Error) => void,
  settled?: () => void,
) {
  let stop: (() => void) | undefined;
  const timer = setTimeout(() => {
    const controller = new AbortController();
    stop = observeResult(load(controller.signal), apply, fail, { controller, settled });
  }, delay);
  return () => {
    clearTimeout(timer);
    stop?.();
  };
}

// Poll after each response. Live views retry errors indefinitely. A job with a
// pending predicate stops at the first failure or terminal response.
export function pollStatus<T>(
  load: () => Promise<T>,
  apply: (value: T) => void,
  setError: (message: string) => void,
  delay: number,
  pending?: (value: T) => boolean,
) {
  let active = true;
  let timer: ReturnType<typeof setTimeout>;
  const poll = async () => {
    let again = !pending;
    try {
      const next = await load();
      if (!active) return;
      apply(next);
      setError("");
      if (pending) again = pending(next);
    } catch (e) {
      if (active) setError((e as Error).message);
    }
    if (active && again) timer = setTimeout(poll, delay);
  };
  void poll();
  return () => {
    active = false;
    clearTimeout(timer);
  };
}

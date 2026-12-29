// For a single request owned by a React effect. Cleanup drops late results,
// including failures thrown while interpreting a successful response.
export function observeResult<T>(
  request: Promise<T>,
  apply: (result: T) => void,
  fail: (error: Error) => void,
  controller?: AbortController,
) {
  let active = true;
  void request
    .then((result) => {
      if (active) apply(result);
    })
    .catch((error) => {
      if (active) fail(error);
    });
  return () => {
    active = false;
    controller?.abort();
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

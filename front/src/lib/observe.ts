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

import { useState } from "react";

export function useSubmission({ clearOnStart = true } = {}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function submit<T>(
    request: () => Promise<T>,
    apply?: (value: T) => void,
  ) {
    setBusy(true);
    if (clearOnStart) setError("");
    try {
      const result = await request();
      apply?.(result);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return { busy, error, setError, submit };
}

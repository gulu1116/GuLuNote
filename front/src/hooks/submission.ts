import { isCancelled } from "../lib/confirm";
import { useState } from "react";

export function useSubmission({ clearOnStart = true } = {}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function submit<T>(
    request: () => Promise<T>,
    apply?: (value: T) => void,
    onCancel?: "ignore" | (() => void),
  ) {
    setBusy(true);
    if (clearOnStart) setError("");
    try {
      const result = await request();
      apply?.(result);
    } catch (e) {
      if (onCancel && isCancelled(e)) {
        if (onCancel !== "ignore") onCancel();
      } else setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return { busy, setBusy, error, setError, submit };
}

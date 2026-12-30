import { isCancelled } from "../lib/confirm";
import { useState } from "react";

export function useSubmission({ clearOnStart = true } = {}) {
  const [active, setBusy] = useState<string | boolean>(false);
  const [error, setError] = useState("");

  async function submit<T>(
    action: (() => Promise<T>) | { key: string; run: () => Promise<T> },
    apply?: (value: T) => void,
    onCancel?: "ignore" | (() => void),
  ) {
    const { key, run } =
      typeof action === "function" ? { key: true, run: action } : action;
    setBusy(key);
    if (clearOnStart) setError("");
    try {
      const result = await run();
      apply?.(result);
    } catch (e) {
      if (onCancel && isCancelled(e)) {
        if (onCancel !== "ignore") onCancel();
      } else setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return { busy: !!active, active, setBusy, error, setError, submit };
}

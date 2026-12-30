import { useRef, type RefObject } from "react";

// Long-lived editor and window callbacks need the value from this render.
export function useLatest<T>(value: T) {
  const ref = useRef(value);
  ref.current = value;
  return ref;
}

// Mutable per-mount state. Don't retain the initial value after a reset.
export function useLazyRef<T extends object>(create: () => T) {
  const ref = useRef<T | null>(null);
  if (ref.current === null) ref.current = create();
  return ref as RefObject<T>;
}

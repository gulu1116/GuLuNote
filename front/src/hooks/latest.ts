import { useRef } from "react";

// Long-lived editor and window callbacks need the value from this render.
export function useLatest<T>(value: T) {
  const ref = useRef(value);
  ref.current = value;
  return ref;
}

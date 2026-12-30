import { useCallback, useLayoutEffect, useRef, useSyncExternalStore } from "react";
import { recoveryScope, subscribeSession } from "../data/session";

// Each visit owns a distinct callback, including when the same view is reopened.
export function useAccessView(key: string) {
  const access = useSyncExternalStore(subscribeSession, recoveryScope, recoveryScope);
  const active = useRef<() => boolean>(null);
  const current = useCallback(function current(): boolean {
    return active.current === current && access === recoveryScope();
  }, [access, key]);
  useLayoutEffect(() => {
    active.current = current;
    return () => { active.current = null; };
  }, [current]);
  return { access, current };
}

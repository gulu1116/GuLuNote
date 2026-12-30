import { useLayoutEffect, useMemo, useSyncExternalStore } from "react";
import { api, recoveryScope, subscribeSession } from "../data/session";

// Manual reloads and 2s ticks can overlap. Show an earlier response until a
// newer one actually arrives, and discard results from a replaced view.
export function useItemPoll<T>(
  path: string,
  apply: (items: T[] | undefined, error: string) => void,
) {
  const access = useSyncExternalStore(subscribeSession, recoveryScope, recoveryScope);
  const view = useMemo(
    () => ({ active: false, issued: 0, shown: 0 }),
    [path, access],
  );
  useLayoutEffect(() => {
    view.active = true;
    return () => {
      view.active = false;
      view.shown = view.issued;
    };
  }, [view]);
  const current = () => view.active && access === recoveryScope();
  async function read(active?: () => boolean) {
    if (!current()) return;
    const request = ++view.issued;
    let items: T[] | undefined;
    let message = "";
    try {
      items = (await api<{ items: T[] }>(path)).items;
    } catch (e) {
      message = (e as Error).message;
    }
    if (!current() || (active && !active()) || request <= view.shown) return;
    view.shown = request;
    apply(items, message);
  }
  function poll(repeat = true) {
    let active = true;
    const load = () => read(() => active);
    void load();
    const timer = repeat ? setInterval(load, 2000) : undefined;
    return () => {
      active = false;
      clearInterval(timer);
    };
  }
  return { access, current, refresh: () => read(), poll };
}

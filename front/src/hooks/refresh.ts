import { useEffect, useReducer } from "react";
import { watchRefresh, type RefreshEvent } from "../lib/observe";

export function useRefreshOn(...events: RefreshEvent[]) {
  const [revision, refresh] = useReducer((v: number) => v + 1, 0);
  useEffect(() => watchRefresh(refresh, events), events);
  return [revision, refresh] as const;
}

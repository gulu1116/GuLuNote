import { watchRefresh } from "../lib/observe";
import { useEffect, useState } from "react";
import { today } from "../data/types";

export function useLibraryDay(zone?: string, watchVisibility = true) {
  const [now, tick] = useState(() => today(zone));
  useEffect(() => {
    const update = () => tick(today(zone));
    update();
    return watchRefresh(
      update,
      watchVisibility ? ["visibilitychange", "focus"] : ["focus"],
      30000,
    );
  }, [zone, watchVisibility]);
  return now;
}

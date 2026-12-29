import { useEffect, useState } from "react";
import { today } from "../data/types";

export function useLibraryDay(zone?: string, watchVisibility = true) {
  const [now, tick] = useState(() => today(zone));
  useEffect(() => {
    const update = () => tick(today(zone));
    update();
    const id = setInterval(update, 30000);
    if (watchVisibility) document.addEventListener("visibilitychange", update);
    window.addEventListener("focus", update);
    return () => {
      clearInterval(id);
      if (watchVisibility) document.removeEventListener("visibilitychange", update);
      window.removeEventListener("focus", update);
    };
  }, [zone, watchVisibility]);
  return now;
}

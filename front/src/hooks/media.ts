import { useEffect, useState } from "react";

// A manual toggle holds until the media query changes, not just until a resize.
export function useMediaState(query: string, invert = false) {
  const [media] = useState(() => window.matchMedia(query));
  const [value, setValue] = useState(media.matches !== invert);
  useEffect(() => {
    const update = () => setValue(media.matches !== invert);
    media.addEventListener("change", update);
    return () => media.removeEventListener("change", update);
  }, [media, invert]);
  return [value, setValue] as const;
}

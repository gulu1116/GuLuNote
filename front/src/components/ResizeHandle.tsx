import { useCallback, useEffect, useState } from "react";

function limit(n: number, min: number, max: number) {
  return Math.round(Math.max(min, Math.min(max, n)));
}

export function usePanelWidth(
  key: string,
  initial: number,
  min: number,
  max: number,
) {
  const storageKey = `gulunote.width.${key}`;
  const [value, update] = useState(() => {
    try {
      const saved = Number(localStorage.getItem(storageKey));
      return saved > 0 ? saved : initial;
    } catch {
      return initial;
    }
  });
  const onChange = useCallback((n: number) => {
    const next = limit(n, min, max);
    update(next);
    try {
      localStorage.setItem(storageKey, String(next));
    } catch {
      /* 本次仍可调整。 */
    }
  }, [min, max, storageKey]);
  const width = limit(value, min, max);
  return [width, { value: width, onChange, min, max, reset: initial }] as const;
}

export function ResizeHandle({
  label,
  value,
  onChange,
  min,
  max,
  reverse = false,
  reset,
}: {
  label: string;
  value: number;
  onChange: (n: number) => void;
  min: number;
  max: number;
  reverse?: boolean;
  reset: number;
}) {
  const shifted = useCallback(
    (start: number, delta: number) =>
      Math.max(min, Math.min(max, start + (reverse ? -delta : delta))),
    [min, max, reverse],
  );
  const [drag, setDrag] = useState<{ x: number; width: number } | null>(null);
  useEffect(() => {
    if (!drag) return;
    const move = (e: PointerEvent) =>
      onChange(shifted(drag.width, e.clientX - drag.x));
    const end = () => setDrag(null);
    document.body.classList.add("resizing");
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", end);
    window.addEventListener("pointercancel", end);
    window.addEventListener("blur", end);
    return () => {
      document.body.classList.remove("resizing");
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", end);
      window.removeEventListener("pointercancel", end);
      window.removeEventListener("blur", end);
    };
  }, [drag, shifted, onChange]);
  return (
    <div
      className="resize-handle"
      role="separator"
      tabIndex={0}
      aria-label={label}
      aria-orientation="vertical"
      aria-valuenow={Math.round(value)}
      aria-valuemin={min}
      aria-valuemax={max}
      title="拖动调整宽度，双击恢复；方向键也可调整"
      onPointerDown={(e) => {
        if (e.button === 0) {
          e.preventDefault();
          setDrag({ x: e.clientX, width: value });
        }
      }}
      onDoubleClick={() => onChange(reset)}
      onKeyDown={(e) => {
        let next: number;
        if (e.key === "ArrowLeft") next = shifted(value, -20);
        else if (e.key === "ArrowRight") next = shifted(value, 20);
        else if (e.key === "Home") next = min;
        else if (e.key === "End") next = max;
        else return;
        e.preventDefault();
        onChange(next);
      }}
    />
  );
}

export function useAvailableWidth(selector: string) {
  const [width, setWidth] = useState(() => window.innerWidth);
  useEffect(() => {
    const element = document.querySelector(selector);
    if (!element) return;
    const observer = new ResizeObserver((entries) =>
      setWidth(entries[0].contentRect.width),
    );
    observer.observe(element);
    return () => observer.disconnect();
  }, [selector]);
  return width;
}

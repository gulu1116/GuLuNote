import { useEffect, useState } from "react";

export function usePanelWidth(
  key: string,
  initial: number,
  min: number,
  max: number,
) {
  const [value, update] = useState(() => {
    try {
      const saved = Number(localStorage.getItem(`gulunote.width.${key}`));
      return saved > 0 ? saved : initial;
    } catch {
      return initial;
    }
  });
  const limit = (n: number) => Math.round(Math.max(min, Math.min(max, n)));
  const set = (n: number) => {
    const next = limit(n);
    update(next);
    try {
      localStorage.setItem(`gulunote.width.${key}`, String(next));
    } catch {
      /* 本次仍可调整。 */
    }
  };
  return [limit(value), set] as const;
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
  reset?: number;
}) {
  const [drag, setDrag] = useState<{ x: number; width: number } | null>(null);
  useEffect(() => {
    if (!drag) return;
    const move = (e: PointerEvent) =>
      onChange(
        Math.max(
          min,
          Math.min(max, drag.width + (e.clientX - drag.x) * (reverse ? -1 : 1)),
        ),
      );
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
  }, [drag, min, max, reverse, onChange]);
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
      onDoubleClick={() => onChange(reset ?? min)}
      onKeyDown={(e) => {
        const delta =
          e.key === "ArrowLeft" ? -20 : e.key === "ArrowRight" ? 20 : 0;
        if (delta || e.key === "Home" || e.key === "End") {
          e.preventDefault();
          onChange(
            e.key === "Home"
              ? min
              : e.key === "End"
                ? max
                : Math.max(
                    min,
                    Math.min(max, value + delta * (reverse ? -1 : 1)),
                  ),
          );
        }
      }}
    />
  );
}

export function useAvailableWidth(
  selector: string,
  initial = window.innerWidth,
) {
  const [width, setWidth] = useState(initial);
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

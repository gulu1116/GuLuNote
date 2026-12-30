import type { ReactNode } from "react";

export function selectOption(value: string | number, label: ReactNode) {
  return (
    <option key={value} value={value}>
      {label}
    </option>
  );
}

export function entryOption([value, label]: readonly [string, string]) {
  return selectOption(value, label);
}

export function titleOption({ id, title }: { id: string; title: string }) {
  return selectOption(id, title);
}

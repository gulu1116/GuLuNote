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

export function checkbox(
  checked: boolean,
  change: (checked: boolean) => void,
  disabled?: boolean,
) {
  return (
    <input
      type="checkbox"
      disabled={disabled}
      checked={checked}
      onChange={(e) => change(e.target.checked)}
    />
  );
}

// Keep selection order and remove all occurrences when clearing an option.
export function toggleOption<T>(items: readonly T[], item: T, add = !items.includes(item)) {
  return add ? [...items, item] : items.filter((x) => x !== item);
}

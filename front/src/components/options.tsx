import type {
  ChangeEvent,
  FormEvent,
  InputHTMLAttributes,
  ReactNode,
  SelectHTMLAttributes,
} from "react";

type ValueField = HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement;

// Stop native navigation before validation, including Enter and external submit buttons.
export function formSubmit<T>(submit: (event: FormEvent<HTMLFormElement>) => T) {
  return (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    return submit(event);
  };
}

// Native fields are read by name from FormData. Keep controlled fields separate.
export function formInput(
  label: string,
  name: string,
  options?: Omit<InputHTMLAttributes<HTMLInputElement>, "name" | "value" | "onChange">,
) {
  return (
    <label>
      {label}
      <input name={name} {...options} />
    </label>
  );
}

// Plain string bindings only. Fields with validation or custom event handling stay explicit.
export function bindValue(value: string, change: (next: string) => void) {
  return {
    value,
    onChange: (e: ChangeEvent<ValueField>) => change(e.target.value),
  };
}

// Without a value attribute, the browser derives the value from the option text.
export function textOption(text: string | number) {
  return <option key={text}>{text}</option>;
}

export function selectOption(value: string | number, label: ReactNode) {
  return (
    <option key={value} value={value}>
      {label}
    </option>
  );
}

export function identifiedOption(id: string, label: string) {
  return selectOption(id, [label, " · ", id.slice(0, 5)]);
}

export function entryOption([value, label]: readonly [string, string]) {
  return selectOption(value, label);
}

export function titleOption({ id, title }: { id: string; title: string }) {
  return selectOption(id, title);
}

// Fixed, nonnumeric keys only. Integer-like option values would sort ahead of the other keys.
export function fixedSelect<T extends string>(
  labels: Record<T, string>,
  value: string | undefined,
  change: (next: NoInfer<T>) => void,
  props?: SelectHTMLAttributes<HTMLSelectElement> & {
    "data-transient"?: boolean;
  },
) {
  return (
    <select
      {...props}
      value={value}
      onChange={(e) => change(e.target.value as T)}
    >
      {Object.entries<string>(labels).map(entryOption)}
    </select>
  );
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

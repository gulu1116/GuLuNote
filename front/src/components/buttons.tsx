import type { MouseEventHandler } from "react";

type Click = MouseEventHandler<HTMLButtonElement>;

// Text actions only. Form actions opt out of the default submit behavior.
function button(className?: string, type?: "button") {
  return (label: string, onClick: Click, disabled?: boolean) => (
    <button
      type={type}
      className={className}
      disabled={disabled}
      onClick={onClick}
    >
      {label}
    </button>
  );
}

export const plainButton = button();
export const primaryButton = button("primary");
export const secondaryButton = button("secondary");
export const textButton = button("text-button");
export const dangerButton = button("danger-button");

export const formTextButton = button("text-button", "button");
export const formSecondaryButton = button("secondary", "button");

export function refreshAlert(error: string, refresh: () => Promise<unknown>) {
  return (
    error && (
      <p role="alert">
        {error}{" "}
        {formTextButton("刷新", () => void refresh())}
      </p>
    )
  );
}

export function menuItem(label: string, onClick: Click, disabled?: boolean) {
  return (
    <button role="menuitem" disabled={disabled} onClick={onClick}>
      {label}
    </button>
  );
}

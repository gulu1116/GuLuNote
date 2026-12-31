import type { MouseEventHandler } from "react";

type Click = MouseEventHandler<HTMLButtonElement>;

// Text actions only. Keep explicit types, refs and extra attributes at the call site.
function button(className?: string) {
  return (label: string, onClick: Click, disabled?: boolean) => (
    <button className={className} disabled={disabled} onClick={onClick}>
      {label}
    </button>
  );
}

export const plainButton = button();
export const primaryButton = button("primary");
export const secondaryButton = button("secondary");
export const textButton = button("text-button");
export const dangerButton = button("danger-button");

export function menuItem(label: string, onClick: Click, disabled?: boolean) {
  return (
    <button role="menuitem" disabled={disabled} onClick={onClick}>
      {label}
    </button>
  );
}

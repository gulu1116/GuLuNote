import type { KeyboardEvent } from "react";

export function isComposing(e: KeyboardEvent) {
  return e.nativeEvent.isComposing || e.keyCode === 229;
}

export function isEnter(e: KeyboardEvent) {
  return e.key === "Enter" && !isComposing(e);
}

export function preventComposingEnter(e: KeyboardEvent) {
  if (e.key === "Enter" && isComposing(e)) e.preventDefault();
}

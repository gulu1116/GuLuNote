import { libraryScope } from "./session";

export function historyKey() {
  return "gulunote.opened." + libraryScope();
}
export function noteHistory(): string[] {
  try {
    const ids = JSON.parse(localStorage.getItem(historyKey()) || "[]");
    return Array.isArray(ids) ? ids : [];
  } catch {
    return [];
  }
}
export function rememberNote(id: string) {
  try {
    if (localStorage.getItem(historyKey() + ".paused") !== "yes")
      localStorage.setItem(
        historyKey(),
        JSON.stringify(
          [id, ...noteHistory().filter((i) => i !== id)].slice(0, 60),
        ),
      );
  } catch {
    /* optional */
  }
}

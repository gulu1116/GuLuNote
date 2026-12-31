import {
  createContext, useCallback, useContext, useLayoutEffect, useMemo, useState,
  useRef, useSyncExternalStore,
} from "react";
import { recoveryScope, subscribeSession } from "../data/session";
import { uid } from "../data/types";

// Keep unfinished inputs in memory for the lifetime of this tool tab.
type Draft = Map<string, unknown>;
type Scope = { fields: Draft; link: URLSearchParams | null };
export const ToolDraft = createContext<Scope | null>(null);

export function useToolLink(params: URLSearchParams) {
  const scope = useContext(ToolDraft);
  return scope ? scope.link : params;
}

export function useToolScope(tool: string, query: URLSearchParams) {
  const access = useSyncExternalStore(subscribeSession, recoveryScope, recoveryScope);
  const drafts = useMemo(() => new Map<string, Draft>(), [tool]);
  const fields = useMemo(() => drafts.get(access) ?? new Map<string, unknown>(), [drafts, access]);
  useLayoutEffect(() => { drafts.set(access, fields); }, [drafts, access, fields]);
  // The same URL may outlive its original library. Never resolve it in a new one.
  const origin = useMemo(() => access, [tool, query]);
  return { access, draft: { fields, link: origin === access ? query : null } };
}

export function useField<T>(name: string, initial: T | (() => T)) {
  const draft = useContext(ToolDraft)?.fields;
  const [value, set] = useState<T>(
    draft?.has(name) ? draft.get(name) as T : initial,
  );
  useLayoutEffect(() => { draft?.set(name, value); }, [draft, name, value]);
  return [value, set] as const;
}

// An identical retry after a library switch must reuse the original receipt.
export function useToolOperation() {
  const [last] = useField("operation", useRef({ key: "", id: "" }));
  return {
    id(payload: unknown) {
      const key = JSON.stringify(payload);
      if (last.current.key !== key) last.current = { key, id: uid() };
      return last.current.id;
    },
    clear() { last.current.key = ""; },
  };
}

// A second save must address our committed revision, never the latest version from another tab.
export function useToolEdit<T extends { id: string; revision: string | number }>(rows?: T[]) {
  const [editing, set] = useField<T | null | undefined>("editing", undefined);
  const [saved, wait] = useField<{ id: string; revision: string } | undefined>("saved", undefined);
  function edit(value: T | null | undefined) {
    wait(undefined);
    set(value);
  }
  useLayoutEffect(() => {
    if (!saved) return;
    const row = rows?.find((r) => r.id === saved.id && String(r.revision) === saved.revision);
    if (row) edit(row);
  }, [rows, saved]);
  function continueEditing(id: string) {
    wait({ id, revision: String(BigInt(editing?.revision ?? 0) + 1n) });
  }
  return { editing, edit, continueEditing, waiting: !!saved };
}

function inputs(form: HTMLFormElement | null) {
  return form && JSON.stringify(Array.from(form.elements, (field) => {
    if (field instanceof HTMLInputElement && field.type === "checkbox") return field.checked;
    if (field instanceof HTMLInputElement || field instanceof HTMLSelectElement) return field.value;
  }));
}

// Preserve native controls without rerendering them on every keystroke.
// Normal submit, cancel and date selection still use the form's own defaults.
export function useToolForm() {
  const draft = useContext(ToolDraft)?.fields;
  const owner = useRef<HTMLFormElement | null>(null);
  const ref = useCallback((form: HTMLFormElement | null) => {
    owner.current = form;
    if (!form || !draft) return;
    const saved = draft.get("form") as FormData | undefined;
    if (saved) {
      draft.delete("form");
      for (const field of form.elements) {
        if (!(field instanceof HTMLInputElement || field instanceof HTMLSelectElement) || !field.name)
          continue;
        if (field instanceof HTMLInputElement && field.type === "checkbox")
          field.checked = saved.getAll(field.name).includes(field.value);
        else if (saved.has(field.name)) field.value = String(saved.get(field.name));
      }
    }
    const access = recoveryScope();
    return () => {
      owner.current = null;
      if (access !== recoveryScope()) draft.set("form", new FormData(form));
    };
  }, [draft]);
  function atSubmit() {
    // Escape and reopen can mount another form for the very same record.
    const source = owner.current;
    const values = inputs(source);
    return {
      current: () => source === owner.current,
      changed: () => inputs(source) !== values,
    };
  }
  return { ref, atSubmit };
}

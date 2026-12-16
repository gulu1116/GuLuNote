// Only mounted editors register here. Metadata changes wait for their pending text.
const editors = new Map<string, () => Promise<void>>();

export function registerPendingEditor(id: string, save: () => Promise<void>) {
  editors.set(id, save);
  return () => {
    if (editors.get(id) === save) editors.delete(id);
  };
}
export async function savePendingEditor(id: string) {
  await editors.get(id)?.();
}
export async function savePendingEditors() {
  for (const save of editors.values()) await save();
}

export type LeaveResult = {
  noteId: string;
  status: "confirmed" | "local" | "needs-action";
};
const guards = new Map<
  string,
  (reason: string) => Promise<LeaveResult["status"]>
>();
export function registerLeaveGuard(
  id: string,
  guard: (reason: string) => Promise<LeaveResult["status"]>,
) {
  guards.set(id, guard);
  return () => {
    if (guards.get(id) === guard) guards.delete(id);
  };
}
export async function prepareLeave(reason: string): Promise<LeaveResult[]> {
  return Promise.all(
    [...guards].map(async ([noteId, guard]) => {
      try {
        return { noteId, status: await guard(reason) };
      } catch {
        return { noteId, status: "needs-action" as const };
      }
    }),
  );
}

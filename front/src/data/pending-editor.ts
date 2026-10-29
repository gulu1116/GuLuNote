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

type Save = () => Promise<void>;
type Status = "confirmed" | "local" | "needs-action";
export type LeaveResult = { noteId: string; status: Status };
type Guard = ((reason: string) => Promise<Status>) & {
  read?: () => InputState;
};
type Entry<T> = { id: string; callback: T };
const editors = new Set<Entry<Save>>();
const guards = new Set<Entry<Guard>>();
function register<T>(entries: Set<Entry<T>>, id: string, callback: T) {
  const entry = { id, callback };
  entries.add(entry);
  return () => {
    entries.delete(entry);
  };
}
export function registerPendingEditor(id: string, save: Save) {
  return register(editors, id, save);
}
export async function savePendingEditor(id: string) {
  for (const entry of [...editors])
    if (entry.id === id && editors.has(entry)) await entry.callback();
}
export async function savePendingEditors() {
  for (const entry of [...editors])
    if (editors.has(entry)) await entry.callback();
}
export function registerLeaveGuard(id: string, guard: Guard) {
  return register(guards, id, guard);
}

type InputState = {
  session: object;
  seq: number;
  dirty: boolean;
  composing: boolean;
  durable: Promise<boolean>;
  verifyLocal?: () => Promise<boolean>;
  conflict: boolean;
};
// The editor supplies live refs. A completed older disk write says nothing about a newer edit.
export function inputGuard(read: () => InputState, save: Save): Guard {
  const guard: Guard = async (reason) => {
    const start = { ...read() };
    if (start.composing) return "needs-action";
    if (start.dirty && !start.conflict && reason !== "mode") await save();
    for (;;) {
      const pending = { ...read() };
      if (pending.composing) return "needs-action";
      if (!pending.dirty) return "confirmed";
      if (pending.session !== start.session) return "needs-action";
      const ok =
        (await pending.durable) &&
        (!pending.verifyLocal || (await pending.verifyLocal()));
      const latest = read();
      if (
        latest.seq !== pending.seq ||
        latest.session !== pending.session ||
        latest.durable !== pending.durable ||
        !latest.dirty
      )
        continue;
      return ok && !latest.composing ? "local" : "needs-action";
    }
  };
  guard.read = read;
  return guard;
}
export async function prepareLeave(reason: string): Promise<LeaveResult[]> {
  const snapshot = [...guards];
  const inputs = snapshot.map(
    (e) => e.callback.read && { ...e.callback.read() },
  );
  const results = await Promise.all(
    snapshot.map(async (entry) => {
      try {
        return await entry.callback(reason);
      } catch {
        return "needs-action" as const;
      }
    }),
  );
  const byId = new Map<string, Status>();
  const severity = { confirmed: 0, local: 1, "needs-action": 2 };
  function merge(id: string, status: Status) {
    if (!byId.has(id) || severity[status] > severity[byId.get(id)!])
      byId.set(id, status);
  }
  snapshot.forEach((entry, i) => {
    const before = inputs[i],
      after = entry.callback.read?.();
    const changed =
      before &&
      after &&
      (after.composing ||
        after.seq !== before.seq ||
        (after.dirty &&
          (after.session !== before.session ||
            after.durable !== before.durable)));
    merge(
      entry.id,
      guards.has(entry) && !changed ? results[i] : "needs-action",
    );
  });
  for (const entry of guards)
    if (!snapshot.includes(entry)) merge(entry.id, "needs-action");
  return [...byId].map(([noteId, status]) => ({ noteId, status }));
}

type Navigation = {
  target: string;
  instance: object;
  noteId: string;
  seq: number;
  composing: boolean;
};
export async function checkNavigation(
  read: () => Navigation | null,
  blocker: { proceed: () => void; reset: () => void },
  beforeProceed: () => Promise<void>,
  onError: (error: unknown) => void,
) {
  const first = read();
  if (!first) return;
  const snapshot = [...guards];
  const inputs = snapshot.map(
    (g) => g.callback.read && { ...g.callback.read() },
  );
  function current() {
    const now = read();
    if (
      !now ||
      now.target !== first!.target ||
      now.instance !== first!.instance ||
      now.noteId !== first!.noteId
    )
      return false;
    if (
      now.composing ||
      now.seq !== first!.seq ||
      snapshot.length !== guards.size ||
      snapshot.some((g, i) => {
        if (!guards.has(g)) return true;
        const latest = g.callback.read?.(),
          original = inputs[i];
        return (
          latest &&
          original &&
          (latest.seq !== original.seq ||
            latest.composing ||
            (latest.dirty &&
              (latest.session !== original.session ||
                latest.durable !== original.durable)))
        );
      })
    ) {
      blocker.reset();
      return false;
    }
    return true;
  }
  try {
    if (!current()) return;
    const results = await prepareLeave("navigate");
    if (!current()) return;
    if (
      !results.some((r) => r.noteId === first.noteId) ||
      results.some((r) => r.status === "needs-action")
    ) {
      blocker.reset();
      return;
    }
    await beforeProceed();
    if (!current()) return;
    const valid = await Promise.all(
      snapshot.map(async (entry) => {
        const input = entry.callback.read?.();
        return (
          !input?.dirty || !input.verifyLocal || (await input.verifyLocal())
        );
      }),
    );
    if (current()) {
      if (valid.every(Boolean)) blocker.proceed();
      else blocker.reset();
    }
  } catch (error) {
    if (current()) {
      onError(error);
      blocker.reset();
    }
  }
}

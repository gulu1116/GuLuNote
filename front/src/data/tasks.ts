import { planPeriods } from "../lib/plan-date";
import { dayOf } from "../lib/task-time";
import { indexById } from "../lib/group-by";
import {
  receiptPath,
  sameScope,
  validCounter,
  type LibraryScope,
} from "./operations";
import {
  uid,
  type Task,
  type LibraryData,
  type NoteLink,
} from "./types";

type TaskFields = Partial<
  Pick<
    Task,
    | "title"
    | "description"
    | "period"
    | "date"
    | "due"
    | "startAt"
    | "endAt"
    | "priority"
    | "status"
    | "taskType"
    | "reminders"
    | "reminderIds"
    | "remark"
    | "next_step"
  >
>;
export type TaskCommand =
  | { type: "task.create"; task: Task; scope?: LibraryScope }
  | {
      type: "task.patch";
      task: Task;
      fields?: TaskFields;
      archive?: boolean;
      restoreEvent?: string;
      previewToken?: string;
      add?: string[];
      remove?: string[];
      // 面板逐项写入前的本地检查，不进入请求体或回执键。
      verifySelection?: (latest: LibraryData, stale?: boolean) => void;
      batch?: ReturnType<typeof taskSelectionBatch>;
    }
  | {
      type: "task.transition";
      task: Task;
      action: "delete" | "restore" | "cancel" | "reopen" | "undo";
      reason?: string;
      eventId?: string;
    }
  | { type: "task.complete"; task: Task; completed: boolean };
export const taskKey = (task: Task) =>
  JSON.stringify([
    task.scope?.library_id,
    task.scope?.library_epoch,
    task.id,
    task.revision,
  ]);
export const taskLinks = (task: Task): NoteLink[] =>
  task.links ??
  (task.noteId
    ? [{ note_id: task.noteId, is_broken: false, reason: null }]
    : []);
export function readTask(t: any): Task {
  const ids: string[] = t.note_ids;
  const links: NoteLink[] | undefined = t.note_links;
  const complete =
    links?.length === ids.length &&
    links?.every((link, i) => link.note_id === ids[i]);
  return {
    id: t.id,
    reminders: t.reminders,
    reminderIds: t.reminder_ids,
    title: t.title,
    remark: t.remark,
    next_step: t.next_step,
    description: t.description,
    period: t.plan_kind,
    date: t.plan_start || "",
    due: t.due_date || "",
    done: !!t.completed_at,
    completedAt: t.completed_at,
    status: t.status ?? (t.completed_at ? "Done" : "Todo"),
    taskType: t.task_type ?? "todo",
    priority: t.priority ?? "normal",
    startAt: t.start_at || "",
    endAt: t.end_at ?? t.due_date ?? "",
    eventId: t.event_id,
    cancelledAt: t.cancelled_at,
    cancelReason: t.cancel_reason,
    trashedAt: t.trashed_at,
    createdAt: t.created_at,
    authorizationVersion: t.authorization_version,
    revision: String(t.revision),
    scope: { library_id: t.library_id, library_epoch: t.library_epoch },
    editToken: complete ? t.edit_token : undefined,
    links: complete
      ? links
      : ids.map((note_id) => ({ note_id, is_broken: false, reason: null })),
    noteId: ids[0] || "",
  };
}

export function dueToday(task: Task, day: string): TaskCommand {
  return {
    type: "task.patch",
    task,
    fields: {
      endAt: day,
      ...(dayOf(task.startAt) > day ? { startAt: "" } : {}),
    },
  };
}

export function taskDiff(base: Task, draft: Task): TaskFields {
  const fields: TaskFields = {};
  if (draft.title !== base.title) fields.title = draft.title;
  if (draft.description !== base.description)
    fields.description = draft.description;
  if (draft.period !== base.period || draft.date !== base.date) {
    fields.period = draft.period;
    fields.date = draft.date;
  }
  if (draft.endAt !== base.endAt) fields.endAt = draft.endAt;
  else if (draft.due !== base.due) fields.due = draft.due;
  if (draft.startAt !== base.startAt) fields.startAt = draft.startAt;
  if (draft.status !== base.status) fields.status = draft.status;
  if (draft.taskType !== base.taskType) fields.taskType = draft.taskType;
  if (draft.priority !== base.priority) fields.priority = draft.priority;
  if (JSON.stringify(draft.reminders) !== JSON.stringify(base.reminders)) {
    fields.reminders = draft.reminders;
    fields.reminderIds = base.reminderIds;
  }
  return fields;
}

function serialize(fields: TaskFields) {
  return {
    title: fields.title,
    description: fields.description,
    plan_kind: fields.period,
    plan_start: fields.date === "" ? null : fields.date,
    due_date:
      fields.endAt !== undefined
        ? undefined
        : fields.due === ""
          ? null
          : fields.due,
    start_at: fields.startAt === "" ? null : fields.startAt,
    end_at: fields.endAt === "" ? null : fields.endAt,
    status: fields.status,
    task_type: fields.taskType,
    reminders: fields.reminders,
    reminder_ids: fields.reminderIds,
    priority: fields.priority,
  };
}

export function taskRequest(c: TaskCommand) {
  const t = c.task;
  const scope = c.type === "task.create" ? c.scope : t.scope;
  if (!scope?.library_epoch || !scope.library_id)
    throw Error("请保留输入，升级并重新打开事项。");
  if (c.type === "task.create")
    return {
      path: "/tasks",
      method: "POST",
      body: {
        ...scope,
        ...serialize(t),
        note_ids: t.links?.map((e) => e.note_id) ?? [],
      },
    };
  if (!t.editToken || !t.revision)
    throw Error("缺少原始版本，请保留输入并重新打开事项。");
  const path = "/tasks/" + t.id;
  const origin = {
    ...scope,
    expected_revision: t.revision,
    edit_token: t.editToken,
    authorization_version: t.authorizationVersion,
  };
  if (c.type === "task.transition")
    return {
      path: path + "/" + c.action,
      method: "POST",
      body: { ...origin, reason: c.reason, event_id: c.eventId },
    };
  if (c.type === "task.complete")
    return {
      path: path + "/completion",
      method: "PUT",
      body: { ...origin, completed: c.completed },
    };
  return {
    path,
    method: "PATCH",
    body: {
      ...origin,
      fields: {
        ...serialize(c.fields ?? {}),
        remark: c.fields?.remark,
        next_step: c.fields?.next_step,
      },
      archive_day_a: c.archive,
      restore_day_a_event_id: c.restoreEvent,
      preview_token: c.previewToken,
      add_note_ids: c.add,
      remove_note_ids: c.remove,
    },
  };
}

type Request = (path: string, options?: RequestInit) => Promise<any>;
type PendingTask = { operationId: string; removal?: PendingRemoval };
export type PendingRemoval = {
  operationId: string;
  task: Task;
  noteId: string;
};
const pending = new Map<string, PendingTask>();

function removalKey(task: Task, noteId: string) {
  return JSON.stringify(
    taskRequest({ type: "task.patch", task, remove: [noteId] }),
  );
}

// 只在当前文档中保留首批未确认的原载。重开面板时不从当前行猜操作号。
export function pendingRemovals(scope: LibraryScope | undefined, noteId: string) {
  const items: PendingRemoval[] = [];
  for (const { removal } of pending.values())
    if (removal?.noteId === noteId && sameScope(removal.task.scope, scope))
      items.push(removal);
  return items;
}

export function matchesRemoval(item: PendingRemoval, task: Task) {
  return (
    linkedToNote(task, item.noteId) &&
    taskKey(task) === taskKey(item.task) &&
    task.editToken === item.task.editToken
  );
}

// 单独核对只读回执。未知、失读、失败均不得落入 submitTask 的重试路径。
export async function checkRemoval(
  item: PendingRemoval,
  api: Request,
  current: () => boolean,
) {
  const { task, operationId, noteId } = item;
  const key = removalKey(task, noteId);
  const verify = () => {
    const entry = pending.get(key);
    if (
      !current() ||
      entry?.removal !== item ||
      entry.operationId !== operationId
    )
      throw Error("核对对象已变化，请重新打开关联事项。");
  };
  verify();
  const receipt = await api(
    receiptPath(operationId, task.scope!.library_epoch),
  );
  verify();
  if (receipt?.state === "unknown") return false;
  const row = receipt?.result;
  if (
    receipt?.state !== "committed" ||
    receipt.status !== 200 ||
    row?.id !== task.id ||
    !sameScope(task.scope, row) ||
    !validCounter(row.revision) ||
    BigInt(row.revision) !== BigInt(task.revision!) + 1n ||
    !Array.isArray(row.note_ids) ||
    row.note_ids.includes(noteId)
  )
    throw Error("无法核实原解除回执，请稍后再核对。");
  pending.delete(key);
  return true;
}

export function pendingLinkUndo(task: Task, noteId: string) {
  if (
    !pending.size ||
    !task.editToken ||
    !task.revision ||
    !task.scope?.library_id ||
    !task.scope.library_epoch
  )
    return false;
  const req = taskRequest({ type: "task.patch", task, add: [noteId] });
  return pending.has(JSON.stringify(req));
}

export async function submitTask(
  c: TaskCommand,
  api: Request,
  beforeWrite?: () => void,
  beforeCheck?: () => Promise<void>,
) {
  const req = taskRequest(c);
  const key = JSON.stringify(req);
  const previous = pending.get(key);
  const operation_id = previous?.operationId || uid();
  const receipt = () => api(receiptPath(operation_id, req.body.library_epoch));
  if (previous) {
    const saved = await receipt();
    if (saved.result) {
      pending.delete(key);
      return saved.result;
    }
  }
  // 旧号回执仍可取回。排队或等回执期间同步可能已更新同一任务。
  if (beforeCheck) await beforeCheck();
  beforeWrite?.();
  const entry: PendingTask = { operationId: operation_id };
  pending.set(key, entry);
  try {
    const result = await api(req.path, {
      method: req.method,
      body: JSON.stringify({ ...req.body, operation_id }),
    });
    pending.delete(key);
    return result;
  } catch (e) {
    const status = (e as { status?: number }).status;
    if (status && status < 500) {
      pending.delete(key);
      throw e;
    }
    const saved = await receipt().catch(() => undefined);
    if (saved?.result) {
      pending.delete(key);
      return saved.result;
    }
    if (
      c.type === "task.patch" &&
      c.batch &&
      !c.batch.restoring &&
      c.remove?.length === 1 &&
      linkedToNote(c.task, c.remove[0]) &&
      removalKey(c.task, c.remove[0]) === key
    ) {
      entry.removal = {
        operationId: operation_id,
        task: c.task,
        noteId: c.remove[0],
      };
      throw Error("解除结果未确认，请按原号核对回执。");
    }
    throw Error("结果未确认，请保留输入，恢复连接后按原内容重试。");
  }
}

// 同步窗口按事项去重。页面与共享缓存各自比较版本，只解析一次被采用的行。
export function taskPatch(
  rows: { id: string; revision: string }[],
  source: "sync" | "receipt" | ReturnType<typeof taskSelectionBatch>,
) {
  const parsed = new Map<string, Task | undefined>();
  for (const row of rows) parsed.set(row.id, undefined);
  return (data: LibraryData) => {
    const current = rows.length > 1 ? new Map<string, Task>() : undefined;
    if (current) {
      for (const t of data.tasks)
        if (parsed.has(t.id) && !current.has(t.id)) current.set(t.id, t);
    }
    const changed = new Set<string>();
    const added: Task[] = [];
    for (const row of rows) {
      const previous = current
        ? current.get(row.id)
        : data.tasks.find((t) => t.id === row.id);
      if (
        source === "sync" &&
        previous &&
        BigInt(previous.revision!) >= BigInt(row.revision)
      )
        continue;
      let task = parsed.get(row.id);
      if (!task) {
        task = readTask(row);
        parsed.set(row.id, task);
        // 撤销必须沿用原回执，不能借用页面或共享缓存中的较新行。
        if (typeof source !== "string") source.confirmed = task;
      }
      if (!sameScope(task.scope, data.taskScope))
        throw Error("知识库已变化，请保留输入并刷新。");
      if (
        source !== "sync" &&
        previous &&
        BigInt(previous.revision!) > BigInt(task.revision!)
      ) {
        if (source === "receipt") throw Error("已有更新版本，请重新核对。");
        continue;
      }
      changed.add(task.id);
      if (!task.trashedAt && !task.cancelledAt) added.push(task);
    }
    if (!changed.size) return data;
    return {
      ...data,
      tasks: added.reverse().concat(data.tasks.filter((t) => !changed.has(t.id))),
      taskPageChanged: !!data.taskCursor,
      // 回执中的计数只反映提交时刻，其他任务也可能已改变同一笔记。
      taskCounts: undefined,
    };
  };
}

export const linkedToNote = (task: Task, id: string) =>
  taskLinks(task).some((edge) => edge.note_id === id);

export const noteTaskVersion = (noteId: string, task: Task) =>
  JSON.stringify([noteId, taskKey(task)]);

function completeSharedTask(row: Task) {
  if (
    typeof row.editToken !== "string" ||
    !row.editToken.trim() ||
    typeof row.title !== "string" ||
    !row.title.trim() ||
    typeof row.description !== "string" ||
    (row.period !== "none" && !planPeriods.includes(row.period)) ||
    typeof row.date !== "string" ||
    typeof row.due !== "string" ||
    typeof row.done !== "boolean" ||
    !Array.isArray(row.links) ||
    row.noteId !== (row.links[0]?.note_id ?? "")
  )
    return false;
  const ids = new Set<string>();
  for (const link of row.links) {
    if (
      typeof link?.note_id !== "string" ||
      !link.note_id.trim() ||
      ids.has(link.note_id) ||
      link.is_broken !== (link.reason !== null) ||
      ![null, "trashed", "deleted", "missing"].includes(link.reason)
    )
      return false;
    ids.add(link.note_id);
  }
  return true;
}

// 面板跨批次只保留修订上界。r3 可否决原选择 r2，但不能否决同为 r3 的解除回执。
export function taskSelectionBatch(
  list: Task[],
  revisions = new Map<string, bigint>(),
  restoring = false,
) {
  const selected = indexById(list);
  const stale = new Set<Task>();
  const key = (task: Task) =>
    JSON.stringify([
      task.scope?.library_id,
      task.scope?.library_epoch,
      task.id,
    ]);
  if (restoring)
    for (const task of list)
      if (
        validCounter(task.revision) &&
        (revisions.get(key(task)) ?? 0n) > BigInt(task.revision)
      )
        stale.add(task);
  return {
    stale,
    restoring,
    confirmed: undefined as Task | undefined,
    observe(rows: Task[]) {
      for (const row of rows) {
        const task = selected.get(row?.id);
        if (
          !task?.scope ||
          !sameScope(task.scope, row.scope) ||
          !validCounter(task.revision) ||
          !validCounter(row.revision)
        ) continue;
        const revision = BigInt(row.revision);
        if (revision <= BigInt(task.revision) || !completeSharedTask(row)) continue;
        const id = key(task);
        if (revision > (revisions.get(id) ?? 0n)) revisions.set(id, revision);
        stale.add(task);
      }
    },
  };
}

// 全局列表可能缺页，也可能比反查或单项重读旧。仅用确有的同对象证据否决原选择。
export function selectionChanged(
  noteId: string,
  original: Task,
  latest: LibraryData,
) {
  if (!sameScope(original.scope, latest.taskScope)) return true;
  const current = latest.tasks.find((task) => task.id === original.id);
  if (!current) return false;
  if (!sameScope(original.scope, current.scope)) return true;
  if (current.revision !== original.revision)
    return BigInt(current.revision ?? 0) > BigInt(original.revision ?? 0);
  return (
    current.editToken !== original.editToken ||
    linkedToNote(current, noteId) !== linkedToNote(original, noteId)
  );
}

// 本代已加载的反查页决定成员与顺序。只有完整反查才能用缺席判定缓存边冲突。
export function noteTaskRows(
  noteId: string,
  reverse: Task[],
  cached: Task[],
  complete = false,
  details: Task[] = [],
  known: ReadonlySet<string> = new Set(),
) {
  const rows = indexById(reverse);
  const conflicts = new Set<string>();
  const candidates = indexById(cached);
  for (const detail of details) {
    const previous = candidates.get(detail.id);
    if (
      !previous ||
      (sameScope(previous.scope, detail.scope) &&
        BigInt(detail.revision!) >= BigInt(previous.revision ?? 0))
    )
      candidates.set(detail.id, detail);
  }
  for (const task of candidates.values()) {
    const current = rows.get(task.id);
    if (!current) {
      rows.set(task.id, task);
      if (complete && linkedToNote(task, noteId)) conflicts.add(task.id);
    } else if (
      sameScope(task.scope, current.scope) &&
      task.editToken &&
      BigInt(task.revision ?? 0) > BigInt(current.revision ?? 0)
    ) {
      if (task.links?.some((edge) => edge.note_id === noteId))
        rows.set(task.id, task);
      else conflicts.add(task.id);
    }
  }
  if (known.size) {
    for (const task of rows.values())
      if (known.has(noteTaskVersion(noteId, task))) conflicts.add(task.id);
  }
  function available(task: Task) {
    const current = rows.get(task.id);
    return (
      !!current &&
      !conflicts.has(task.id) &&
      !!task.editToken &&
      (task === current ||
        (task.editToken === current.editToken &&
          taskKey(task) === taskKey(current) &&
          linkedToNote(task, noteId) === linkedToNote(current, noteId)))
    );
  }
  return {
    rows,
    members: reverse.map((task) => rows.get(task.id)!),
    conflicts,
    available,
  };
}

// 每次重新反查都创建独立的读代次，首、续页与错误一起失效。
export function reverseTaskQuery(
  api: Request,
  id: string,
  scope: LibraryScope | undefined,
  accept: (rows: Task[], total: number, cursor: string) => void,
  fail: (reason: string) => void,
) {
  let live = true;
  let rows: Task[] = [];
  let cursor = "";
  let revision: string | undefined;
  return {
    close() {
      live = false;
    },
    async load() {
      const params = new URLSearchParams({ note_id: id, limit: "100", cursor });
      try {
        const page = await api("/tasks?" + params);
        if (!live) return;
        if (page.items.some((r: Task["scope"]) => !sameScope(r, scope)))
          throw Error("请重新打开当前知识库。");
        if (cursor && page.list_revision !== revision)
          throw Error("关联事项已变化，请重新打开。");
        rows = [...rows, ...page.items.map(readTask)];
        revision = page.list_revision;
        cursor = page.next_cursor || "";
        accept(rows, page.total, cursor);
      } catch (e) {
        if (live) fail((e as Error).message);
      }
    },
  };
}

export function applyDemoTask(data: LibraryData, c: TaskCommand) {
  if (c.type === "task.create") {
    if (!c.task.title.trim()) throw Error("请输入事项标题");
    data.tasks.push({ ...c.task, revision: "1" });
    return;
  }
  const task = data.tasks.find((t) => t.id === c.task.id);
  if (!task || task.revision !== c.task.revision)
    throw Error("事项已变化，请重新核对。");
  if (c.type === "task.transition") {
    if (c.action === "delete") task.trashedAt = new Date().toISOString();
    if (c.action === "cancel") task.cancelledAt = new Date().toISOString();
    if (c.action === "restore") task.trashedAt = null;
    if (c.action === "reopen") task.cancelledAt = null;
  } else if (c.type === "task.complete") task.done = c.completed;
  else {
    Object.assign(task, c.fields);
    const links = new Map(taskLinks(task).map((edge) => [edge.note_id, edge]));
    for (const id of c.remove ?? []) links.delete(id);
    for (const note_id of c.add ?? []) {
      if (!data.notes.some((n) => n.id === note_id)) throw Error("笔记不可用");
      links.set(note_id, { note_id, is_broken: false, reason: null });
    }
    task.links = [...links.values()];
    task.noteId = task.links[0]?.note_id || "";
  }
  task.revision = String(BigInt(task.revision ?? "0") + 1n);
}

// 仅记录此标签页本次打开过的 ID，按库与世代隔离。
const recent = new Map<string, string[]>();
export function recentTaskSources(kind: "task" | "note", scope?: LibraryScope) {
  return (
    recent.get(
      JSON.stringify([kind, scope?.library_id, scope?.library_epoch]),
    ) ?? []
  );
}
export function rememberTaskSource(
  kind: "task" | "note",
  scope: LibraryScope | undefined,
  id: string,
) {
  const rows = recentTaskSources(kind, scope);
  recent.set(
    JSON.stringify([kind, scope?.library_id, scope?.library_epoch]),
    [id, ...rows.filter((x) => x !== id)].slice(0, 30),
  );
}

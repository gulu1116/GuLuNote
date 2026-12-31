import { checkFolderSave } from "../lib/domain";
import { tagChanges } from "../lib/tags";
import { idSet } from "../lib/group-by";
import { ask, cancelled } from "../lib/confirm";
import { mergeDevice } from "./device-settings";
import { assertSettled } from "./drafts";
import { originalNote } from "./edit-session";
import { downloadTransfer } from "./jobs";
import { folderHeads, publish, state, tagNamed } from "./listing";
import { sectionByCode } from "./sections";
import { local, rememberBodies } from "./note-cache";
import { authorization, checkScope, editGrant, sameScope } from "./operations";
import { saveContent } from "./outbox";
import { submit } from "./requests";
import {
  hydrated,
  loadServer,
  readBackNote,
  settings,
} from "./server";
import { api, boot, checkAccess, connect, connection, recoveryScope, write } from "./session";
import {
  CancelledSettings,
  saveSettings,
  settingsKey,
  pendingSettings,
} from "./settings";
import { readTask, submitTask, taskPatch, type TaskCommand } from "./tasks";
import {
  type Folder,
  type LibraryData,
  type Note,
  type NotePatch,
  type Preferences,
  type Section,
  type Task,
  uid,
} from "./types";
import { checksum } from "./sha256";

// A dialog may still hold the original revision while its visible row refreshes.
export function patchNote(note: Note, patch: NotePatch, original = note) {
  return { type: "note.meta", original, id: note.id, patch } as const;
}

export type Command =
  | { type: "note.create"; note: Note; recover?: boolean }
  | {
      type: "note.content";
      session?: import("./edit-session").EditSession;
      id: string;
      title: string;
      body: string;
      manual: boolean;
    }
  | { type: "note.meta"; original?: Note; id: string; patch: NotePatch }
  | { type: "note.rename"; original?: Note; id: string; title: string }
  | { type: "note.delete"; id: string }
  | { type: "folder.save"; folder: Folder; create?: boolean }
  | { type: "folder.delete"; id: string }
  | TaskCommand
  | { type: "task.page"; cursor: string }
  | {
      type: "history.restore";
      original?: Note;
      token?: string;
      id: string;
      versionId: string;
    }
  | {
      type: "preferences";
      preferences: Preferences;
      form?: string;
      review?: (lines: string[]) => Promise<boolean>;
    }
  | { type: "asset.delete"; id: string; note: Note };

const aliases = new Map<string, string>();
export const resolveCreated = (id: string) => aliases.get(id) || id;

const root = (section: string) =>
  sectionByCode(boot.sections, section)!.root_folder_id;
export function previewRestore(note: Note, versionId: string) {
  return restoreVersion(note.id, note, versionId);
}

async function restoreVersion(
  id: string,
  original: Note | undefined,
  versionId: string,
  commit?: { token?: string },
) {
  const origin = originalNote(original);
  await assertSettled(id, origin);
  if (commit && (!commit.token || original?.id !== id))
    throw Error("请先预览恢复");
  checkScope(await connect(), origin);
  return submit("/notes/" + id + (commit ? "/restore" : "/restore-preview"), "POST", {
    ...editGrant(origin),
    operation_id: uid(),
    current_revision: origin.base_revision,
    preview_token: commit?.token,
    version_id: versionId,
  });
}

async function property(
  c: Extract<Command, { type: "note.meta" | "note.rename" }>,
) {
  const note = c.original,
    origin = originalNote(note);
  if (!note || note.id !== c.id) throw Error("请重新打开笔记");
  const base = {
    ...editGrant(origin),
    operation_id: uid(),
    expected_revision: origin.base_revision,
  };
  const url = "/notes/" + c.id;
  const patch = c.type === "note.meta" ? c.patch : {};
  const flags = {
    favorite: "favorite",
    pinned: "pin",
    archivedAt: "archive",
  } as const;
  for (const field of Object.keys(flags) as (keyof typeof flags)[]) {
    if (!(field in patch)) continue;
    if (
      Object.keys(patch).length !== 1 ||
      (field !== "archivedAt" && typeof patch[field] !== "boolean")
    )
      throw Error("一次只能更改一个标志");
    const value = !!patch[field];
    checkScope(await connect(), origin);
    const result = await submit(url + "/" + flags[field], "PUT", {
      ...base,
      value,
    });
    if (result.id !== c.id || result.library_epoch !== origin.library_epoch)
      throw Error("标志回执不匹配");
    return;
  }
  const fields: Record<string, unknown> = {};
  if (c.type === "note.rename") fields.title = c.title.trim();
  if (
    "folderId" in patch &&
    (note.folderId !== patch.folderId || note.section !== patch.section)
  ) {
    fields.target_folder_id =
      patch.folderId || root(patch.section || note.section);
    fields.expected_tree_revision = note.treeRevision;
  }
  for (const key of ["note_type", "remark", "next_step"] as const)
    if (key in patch) fields[key] = patch[key];
  if (patch.tags) Object.assign(fields, tagChanges(note, patch.tags));
  await assertSettled(c.id, origin);
  checkScope(await connect(), origin);
  await submit(url + "/metadata", "PATCH", { ...base, ...fields });
}

const creating = new Map<string, Promise<{ id: string; data: LibraryData }>>();
export function createOnce(note: Note) {
  const scope = authorization(boot);
  const params = {
    ...scope,
    folder_id: note.folderId || root(note.section),
    title: note.title.trim(),
    markdown: note.body,
  };
  const key = JSON.stringify(params);
  let intent = creating.get(key);
  if (!intent) {
    intent = (async () => {
      // The local placeholder ID changes on another click. Only persist the
      // scope, operation number and committed ID, never the title or body.
      const identity = JSON.stringify([
        note.section,
        note.folderId || null,
        params.title,
        params.markdown,
      ]);
      const slot =
        "gulunote.create." +
        (await checksum(new TextEncoder().encode(identity).buffer));
      const saved = sessionStorage.getItem(slot);
      const proof = saved
        ? JSON.parse(saved)
        : {
            ...scope,
            folder_id: params.folder_id,
            operation_id: uid(),
          };
      const current = await connect();
      checkScope(current, scope);
      if (saved) checkScope(current, proof);
      if (proof.folder_id !== params.folder_id || !proof.operation_id)
        throw Error("未确认的新建目标已变化，请核对后另建");
      if (!proof.created_id) {
        const body = { ...params, operation_id: proof.operation_id };
        sessionStorage.setItem(slot, JSON.stringify(proof));
        const result = await submit("/notes", "POST", body, !!saved);
        if (
          !sameScope(result, scope) ||
          typeof result.id !== "string" ||
          !result.id
        )
          throw Error("知识库已变化");
        proof.created_id = result.id;
        sessionStorage.setItem(slot, JSON.stringify(proof));
      }
      const id: string = proof.created_id;
      try {
        const data = await readBackNote(id, { creation: proof });
        checkScope(boot, proof);
        checkScope(boot, originalNote(data.notes.find((n) => n.id === id)));
        hydrated.add(id);
        sessionStorage.removeItem(slot);
        return { id, data };
      } catch (cause) {
        throw new Error(
          "笔记已创建，暂时无法在线读回。请核对连接和权限后重试，将继续打开原笔记。",
          { cause },
        );
      }
    })().finally(() => creating.delete(key));
    creating.set(key, intent);
  }
  return intent.then(({ id, data }) => {
    aliases.set(note.id, id);
    return data;
  });
}

// 撤销可能在上次写回很久后才重试。只读同一个已提交窗口，不改变本页的同步位置。
async function checkUndoCache(c: Extract<Command, { type: "task.patch" }>) {
  const tx = (await local).transaction("state");
  const [savedBoot, cache] = await Promise.all([
    tx.store.get("bootstrap"),
    tx.store.get("cache"),
    tx.done,
  ]);
  if (
    sameScope(c.task.scope, savedBoot) &&
    cache?.epoch === c.task.scope?.library_epoch &&
    sameScope(c.task.scope, cache?.data?.taskScope) &&
    Array.isArray(cache?.data?.tasks)
  )
    c.batch?.observe(cache.data.tasks);
}

let commands: Promise<unknown> = Promise.resolve();
export function executeServer(c: Command): Promise<LibraryData> {
  if (c.type === "note.create") return createOnce(c.note);
  if (c.type === "note.content") {
    if (!c.session || c.id !== c.session.noteId)
      return Promise.reject(Error("缺少原编辑会话，输入已隔离"));
    return saveContent(c.session, { title: c.title, body: c.body }, c.manual)
      .then((id) => readBackNote(id, "edit"));
  }
  const access = boot ? recoveryScope() : undefined;
  const operation = commands.catch(() => {}).then(() => applyServer(c, access));
  commands = operation;
  return operation;
}
async function applyServer(
  c: Exclude<Command, { type: "note.create" | "note.content" }>,
  access?: string,
) {
  if (loadServer.pending()) await loadServer();
  if (!boot) await connect();
  // A queued command must not inherit a later refresh's library or permissions.
  if (access === undefined) access = recoveryScope();
  else checkAccess(access);
  const id = "id" in c ? c.id : "";

  switch (c.type) {
    case "note.rename":
    case "note.meta":
      await property(c);
      return readBackNote(id, "edit");
    case "folder.save": {
      const f = c.folder;
      const old = folderHeads.get(f.id);
      checkFolderSave(!!old, c.create);
      const parent = f.parentId || root(f.section);
      if (!old) {
        const r = await write("/folders", { parent_id: parent, name: f.name });
        aliases.set(f.id, r.id);
      } else {
        if (
          f.libraryEpoch !== boot.library_epoch ||
          f.revision !== String(old.revision)
        )
          throw Error("目录已变化，请重新打开");
        let rev = f.revision;
        let tree = f.treeRevision;
        if (old.name !== f.name) {
          const r = await write(
            `/folders/${f.id}/name`,
            { name: f.name, expected_revision: rev },
            "PUT",
          );
          checkAccess(access);
          rev = r.revision;
          tree = r.tree_revision;
        }
        if (old.parent_id !== parent) {
          const preview = await api("/folders/" + f.id + "/impact");
          if (preview.tree_revision !== tree)
            throw Error("请重新核对目录影响");
          // 拖放也会走到这里：有内容的目录先说明影响范围，空目录直接移动。
          const contents = [
            [preview.descendants, "个子目录"],
            [preview.notes, "篇笔记"],
          ]
            .filter(([n]) => Number(n) > 0)
            .map(([n, unit]) => n + " " + unit);
          if (contents.length) {
            checkAccess(access);
            const confirmed = await ask({
              title: "移动文件夹",
              message: `将「${f.name}」连同其中内容一起移动。`,
              detail: ["包含 " + contents.join("、")],
              confirm: "移动",
            });
            if (!confirmed) throw cancelled("已取消移动");
          }
          checkAccess(access);
          await write(`/folders/${f.id}/move`, {
            library_epoch: f.libraryEpoch,
            expected_revision: rev,
            expected_tree_revision: tree,
            target_parent_id: parent,
          });
        }
      }
      break;
    }
    case "note.delete":
    case "folder.delete": {
      const kind = c.type === "note.delete" ? "notes" : "folders";
      const current =
        kind === "notes"
          ? state.notes.find((n) => n.id === id)
          : folderHeads.get(id);
      if (!current) throw Error("对象已变化，请重新核对");
      const scope = {
        library_id: boot.library_id,
        library_epoch: boot.library_epoch,
      };
      const preview = await write("/recycle-previews", {
        ...scope,
        target_type: kind === "notes" ? "note" : "folder",
        target_id: id,
      });
      if (preview.expected_revision !== String(current.revision))
        throw Error("对象已变化，请刷新核对");
      const count = (n: unknown, unit: string) =>
        Number(n) > 0 ? [n + " " + unit] : [];
      const contents =
        kind === "folders"
          ? [
              ...count(Number(preview.folders) - 1, "个子目录"),
              ...count(preview.notes, "篇笔记"),
            ]
          : [];
      const related = [
        ...count(preview.assets, "个原件"),
        ...count(preview.tasks, "条任务关联"),
        ...count(preview.backlinks, "条反链"),
        ...count(preview.rules, "条规则"),
      ];
      const earlier = [
        ...count(preview.previously_trashed, "篇笔记"),
        ...count(preview.previously_trashed_folders, "个目录"),
      ];
      const name = kind === "notes" ? current.title : current.name;
      // 只涉及笔记本身时直接移入回收站，可在回收站恢复，不再逐项确认。
      if (kind === "folders" || related.length) {
        checkAccess(access);
        const confirmed = await ask({
          title: kind === "notes" ? "移入回收站" : "删除文件夹",
          message: `将「${name || "未命名"}」移入回收站，之后可在回收站恢复。`,
          detail: [
            ...(contents.length ? ["包含 " + contents.join("、")] : []),
            ...(related.length ? ["涉及 " + related.join("、")] : []),
            ...(earlier.length
              ? ["不含此前回收的 " + earlier.join("和")]
              : []),
          ],
          confirm: "移入回收站",
          danger: true,
        });
        if (!confirmed) throw cancelled("已取消回收");
      }
      checkAccess(access);
      await write("/" + kind + "/" + id + "/trash", {
        ...scope,
        expected_revision: preview.expected_revision,
        preview_token: preview.preview_token,
      });
      break;
    }
    case "history.restore":
      await restoreVersion(id, c.original, c.versionId, c);
      return readBackNote(id, "edit");
    case "asset.delete": {
      const a = state.assets.find((a) => a.id === id)!;
      const n = c.note;
      if (!n.origin || n.id !== a.noteId) throw Error("请重新打开原笔记");
      checkScope(boot, n.origin);
      await write(`/notes/${a.noteId}/assets/${id}/detach`, {
        ...editGrant(n.origin),
        expected_revision: n.revision,
      });
      break;
    }
    case "task.page": {
      if (state.taskPageChanged || state.taskCursor !== c.cursor)
        throw Error("列表已变化，请刷新后继续。");
      const page = await api(
        "/tasks?limit=100&cursor=" + encodeURIComponent(c.cursor),
      );
      if (
        state.taskPageChanged ||
        state.taskCursor !== c.cursor ||
        page.list_revision !== state.taskListRevision
      )
        throw Error("列表已变化，请刷新后继续。");
      const tasks = page.items.map(readTask);
      if (tasks.some((t: Task) => !sameScope(t.scope, state.taskScope)))
        throw Error("知识库已变化，请刷新。");
      const ids = idSet(state.tasks);
      return publish({
        ...state,
        tasks: [...state.tasks, ...tasks.filter((t: Task) => !ids.has(t.id))],
        taskCursor: page.next_cursor,
      });
    }
    case "task.create":
    case "task.patch":
    case "task.transition":
    case "task.complete": {
      const scope = c.type === "task.create" ? c.scope : c.task.scope;
      if (
        !sameScope(scope, boot) ||
        !sameScope(scope, state.taskScope) ||
        !boot.capabilities.edit_token_v1
      )
        throw Error("知识库或写入能力已变化，请保留输入并重新打开。");
      const panel = c.type === "task.patch" ? c.batch : undefined;
      const row = await submitTask(
        c,
        api,
        () => {
          if (c.type === "task.patch")
            c.verifySelection?.(state, panel?.stale.has(c.task));
        },
        c.type === "task.patch" && panel?.restoring
          ? () => checkUndoCache(c).catch(() => {})
          : undefined,
      );
      if (loadServer.pending()) await loadServer();
      if (c.type === "task.create") aliases.set(c.task.id, row.id);
      if (!sameScope(scope, boot))
        throw Error("知识库已变化，请先核对原库回执。");
      const mergeTasks = taskPatch([row], panel ?? "receipt");
      publish(mergeTasks(state));
      if (c.type === "task.create" && state.taskTotal !== undefined)
        state.taskTotal++;
      const shared = await rememberBodies(
        { notes: [], versions: [], assets: [] },
        scope!.library_epoch,
        {
          data: state,
          library: scope!.library_id,
          patch: true,
          mergeTasks,
        },
      ).catch(() => {
        connection.notice = "事项写入已确认，本机缓存未更新。";
      });
      if (c.type === "task.patch" && shared) c.batch?.observe(shared);
      return state;
    }
    case "preferences": {
      const form = c.form || "editor";
      const previous = state.preferences;
      const result = await saveSettings(
        c.preferences,
        previous,
        settings,
        form,
        c.review,
      );
      if (result === false) throw new CancelledSettings("已取消，输入已保留");
      const key = settingsKey(c.preferences.settingsScope || "", form);
      try {
        const skipped = await mergeDevice(c.preferences, previous);
        if (skipped.length)
          connection.notice = "其他页面已修改相同的设备偏好，已保留较新值。";
      } catch {
        const reason = result
          ? "库设置已保存，本机显示偏好未保存"
          : "本机显示偏好未保存";
        if (!pendingSettings(key))
          localStorage.setItem(
            key,
            JSON.stringify({ values: c.preferences, reason, deviceOnly: true }),
          );
        throw Error(reason);
      }

      if (result?.job_ids.length)
        connection.notice = "设置已保存，历史清理请查看后台任务";
      break;
    }
    default:
      throw Error("此功能尚未接入真实服务");
  }
  return loadServer();
}

export async function noteBatch(
  action: "batch" | "batch-preview",
  params: Record<string, unknown>,
) {
  const scope = authorization(boot);
  checkScope(await connect(), scope);
  const result = await submit("/notes/" + action, "POST", {
    ...params,
    ...scope,
    operation_id: uid(),
  });
  if (result.transfer_id) await downloadTransfer(result);
  return result;
}

export function selectNotes(
  section: Section | undefined,
  folderId: string,
  tag: string,
  archived: boolean,
) {
  const section_id = section && sectionByCode(boot.sections, section)?.id;
  const tag_id = tag ? tagNamed(tag)?.id : undefined;
  if ((section && !section_id) || (tag && !tag_id))
    throw Error("所选范围已变化，请重新选择");
  return noteBatch("batch-preview", {
    action: "select",
    matching: {
      section_id,
      folder_id: ["root", "favorites"].includes(folderId)
        ? undefined
        : folderId,
      tag_id,
      favorite: folderId === "favorites",
      archived,
    },
  });
}

type StructureItem = {
  event_id: string;
  field: string;
  before: unknown;
  after: unknown;
  time: string;
  source: string;
  batch_id?: string;
  available: boolean;
};
export async function structureHistory(note: Note) {
  const origin = originalNote(note);
  const result = await api<{
    revision: string;
    library_epoch: string;
    library_id: string;
    tree_revision: string;
    items: StructureItem[];
  }>("/notes/" + note.id + "/structure");
  if (
    !sameScope(result, origin) ||
    result.revision !== origin.base_revision
  )
    throw Error("笔记已变化，请重新打开核对");
  return result;
}
export async function undoStructure(
  note: Note,
  treeRevision: string,
  item: StructureItem,
) {
  const origin = originalNote(note);
  await assertSettled(note.id, origin);
  checkScope(await connect(), origin);
  await submit("/notes/" + note.id + "/structure/undo", "POST", {
    ...editGrant(origin),
    operation_id: uid(),
    expected_revision: origin.base_revision,
    expected_tree_revision: treeRevision,
    event_id: item.event_id,
    field: item.field,
  });
  return readBackNote(note.id, "edit");
}

import { answerSources, exactScope } from "../lib/question-materials";
import { confirmScope, type SendPreview } from "../lib/scope-preview";
import { mergeTask, readTask, sameScope, submitTask } from "./tasks";
import { readDevice, mergeDevice } from "./device-settings";
import {
  CancelledSettings,
  saveSettings,
  settingsKey,
  pendingSettings,
} from "./settings";
import { anchor, checksum, type UploadAnchor } from "./upload-anchor";
import {
  persist,
  requireReceipt,
  proof,
  checkScope,
  acknowledge,
  assertSettled,
  type Origin,
} from "./edit-session";
import { isNetworkError, requestError } from "../lib/network-errors";
import { sanitizeKnowledgeCache } from "../lib/knowledge-cache";
import {
  local,
  migrateCache,
  rememberBodies,
  SnapshotChanged,
  sharedCursor,
  invalidateCursor,
  pinBundle,
  offlineBody,
  cacheMatches,
  type BodyIndex,
  type OfflinePin,
} from "./note-cache";
import { descendants } from "../lib/domain";
import { ask, cancelled } from "../lib/confirm";
import { aiErrorMessage } from "../lib/ai-errors";
import {
  defaultPreferences,
  sectionNames,
  type LibraryData,
  type Task,
  type Note,
  type Folder,
  type Section,
  uid,
} from "./types";
import type { Command } from "./repository";
const hydrated = new Set<string>();
let settings: any = {};
let boot: any;
let state: LibraryData;
// A different document can commit its cursor without updating this module.
let applied: { library: string; epoch: string; cursor: string } | undefined;
let listingGeneration = 0;
let tags: any[] = [];
let folderHeads = new Map<string, any>();
let refreshing: Promise<LibraryData> | undefined;
let syncNotice = "";
let online = true;
export const capabilities = () => boot?.capabilities;
export const getLibraryId = (): string => boot?.library_id || "demo";
export const libraryScope = () =>
  boot ? boot.library_id + "." + boot.library_epoch : "demo";
export const getAuthorizationVersion = () => boot?.authorization_version;
export const getLibraryEpoch = () => boot?.library_epoch || "";
export const getSyncNotice = () => syncNotice;
const aliases = new Map<string, string>();
export const resolveCreated = (id: string) => aliases.get(id) || id;
// Browsers clone sessionStorage when duplicating a tab. Each document needs its
// own writer identity; older drafts remain available through explicit recovery.
const writer = uid();
export async function api<T = any>(
  path: string,
  options: RequestInit = {},
  retrySession = true,
): Promise<T> {
  const fail = (cause: unknown): never => {
    const error = requestError(cause, options.signal || undefined);
    if (isNetworkError(error)) online = false;
    throw error;
  };
  const featureVersion = boot?.capabilities?.feature_state?.version;
  const accountStatus = /^\/providers\/[^/]+\/codex\/status$/.test(path);
  const outbound =
    /^\/(ai\/(scope-preview|questions|analyses|selection\/apply|organization\/(rules|batches|apply))|providers\/[^/]+\/(test|models|codex\/(models|login)))/.test(
      path,
    ) &&
    (options.method === "POST" || path.endsWith("/models"));
  if (outbound && retrySession) {
    const current = (await connect()).capabilities;
    if (!featureVersion || featureVersion !== current?.feature_state?.version)
      throw Error("权限已变化，请刷新并重新确认");
    if (!current.ai && !path.endsWith("/organization/rules"))
      throw Error("AI 调用已停用，输入仍保留");
  }
  const res = await fetch("/api/v1" + path, {
    ...options,
    signal: options.signal || AbortSignal.timeout(15000),
    headers: {
      "Content-Type": "application/json",
      ...(boot ? { "X-CSRF-Token": boot.csrf_token } : {}),
      ...((outbound || accountStatus) && featureVersion
        ? { "X-Feature-Version": featureVersion }
        : {}),
      ...options.headers,
    },
  }).catch(fail);
  const body = await res.json().catch((cause) => {
    if (cause?.name === "SyntaxError")
      return { error: { message: "服务返回了无法解析的响应" } };
    return fail(cause);
  });
  if (
    !res.ok &&
    body.error?.code === "CSRF_FAILED" &&
    retrySession &&
    path !== "/bootstrap"
  ) {
    const fresh = await connect();
    if (
      outbound &&
      featureVersion !== fresh.capabilities?.feature_state?.version
    )
      throw Error("权限已变化，请重新确认");
    return api<T>(path, options, false);
  }
  if (!res.ok)
    throw Object.assign(new Error(body.error?.message || "请求失败"), {
      code: body.error?.code,
      status: res.status,
    });
  if (!Object.prototype.hasOwnProperty.call(body, "data"))
    throw Error("服务返回了无效响应，请重试");
  return body.data;
}
export const recoveryScope = () =>
  JSON.stringify([
    libraryScope(),
    boot?.authorization_version,
    boot?.capabilities?.management,
  ]);
export type RecoveryGroup = { kind: "note" | "folder"; id: string };

// 只接受按原库、世代和笔记定点授权的组。旧服务忽略参数返回的列表没有此含义。
export async function recoveryGroup(
  noteId: string,
  scope: string,
): Promise<RecoveryGroup | null> {
  if (
    !boot?.library_id ||
    !boot.library_epoch ||
    recoveryScope() !== scope ||
    !noteId
  )
    return null;
  const query = new URLSearchParams({
    note_id: noteId,
    library_id: boot.library_id,
    library_epoch: boot.library_epoch,
  });
  try {
    const result = await api("/trash?" + query, { cache: "no-store" }, false);
    const group = result?.group;
    if (
      scope !== recoveryScope() ||
      !group ||
      Object.keys(result).length !== 1 ||
      Object.keys(group).length !== 2 ||
      typeof group?.id !== "string" ||
      !/^[a-zA-Z0-9_-]+$/.test(group.id) ||
      !(
        group.kind === "folder" ||
        (group.kind === "note" && group.id === noteId)
      )
    )
      return null;
    return { id: group.id, kind: group.kind };
  } catch {
    return null;
  }
}

let connecting: Promise<any> | undefined;
export function connect(): Promise<any> {
  if (!connecting)
    connecting = (async () => {
      boot = await api("/bootstrap");
      if (!online) syncNotice = "";
      online = true;
      await (await local).put("state", boot, "bootstrap");
      return boot;
    })().finally(() => {
      connecting = undefined;
    });
  return connecting;
}
export async function write(
  path: string,
  data: object = {},
  method = "POST",
  signal?: AbortSignal,
  keepalive = false,
) {
  if (!boot) await connect();
  return api(path, {
    method,
    signal,
    keepalive,
    body: JSON.stringify({
      operation_id: uid(),
      library_epoch: boot.library_epoch,
      ...data,
    }),
  });
}
// 只为这次用户确认生成登录请求。新增服务要等本地记录落库后才有服务 ID。
export async function confirmCodexLogin(method: "browser" | "device") {
  const scope = recoveryScope(),
    version = capabilities()?.feature_state?.version;
  if (
    !(await ask({
      title: "登录 Codex",
      message:
        method === "device"
          ? "确认连接官方服务并获取本次登录的设备码？"
          : "确认连接官方服务，在新窗口中登录 Codex 账号？",
      confirm: "继续登录",
    }))
  )
    return null;
  let used = false;
  return async ({ id, revision }: { id: string; revision: string }) => {
    if (used) throw Error("请重新确认登录");
    used = true;
    await connect();
    const current = capabilities();
    if (!current?.management) throw Error("请在运行 GuLuNote 的电脑上登录");
    if (!current.ai) throw Error("AI 调用已关闭，请开启后再登录");
    if (
      !version ||
      scope !== recoveryScope() ||
      version !== current.feature_state?.version
    )
      throw Error("知识库或权限已变化，请核对后重新登录");
    return api(
      "/providers/" + encodeURIComponent(id) + "/codex/login",
      {
        method: "POST",
        headers: { "X-Confirm-Login": id },
        signal: AbortSignal.timeout(60000),
        body: JSON.stringify({
          operation_id: uid(),
          library_epoch: getLibraryEpoch(),
          expected_revision: revision,
          method,
        }),
      },
      false,
    );
  };
}

type QuestionIntent = {
  operation: string;
  library: string;
  version: string;
  authorization: string;
};

// 问题可能已经外发。原上下文和输入沿用旧存储键，旧版的裸操作号也只能查回执。
type DeliveryOptions = { review: boolean; signal?: AbortSignal };
const isOnline = () => globalThis.navigator?.onLine !== false;
export async function submitAI(
  key: string,
  data: object,
  path = "/ai/questions",
  delivery?: DeliveryOptions,
) {
  const request = await prepareAI(key, data, path, delivery?.signal);
  if (request.preview && (delivery?.review ?? true) && !(await confirmScope(request.preview)))
    throw new DOMException("已取消发送，请核对范围后重新预览", "PreviewCancelled");
  return request.send();
}

// 预览与提交共用同一份输入、授权及回执。多批整理先取得各批预览，再统一确认。
export async function prepareAI(
  key: string,
  data: object,
  path: string,
  signal?: AbortSignal,
) {
  if (!isOnline()) throw Error("离线时仅保留输入，请联网后重新预览");
  if (!boot) await connect();
  const raw = sessionStorage.getItem(key);
  const library = libraryScope();
  const version = boot.capabilities?.feature_state?.version;
  const authorization = boot.authorization_version;
  const epoch = boot.library_epoch;
  const pending: QuestionIntent[] = !raw
    ? []
    : raw.startsWith("[")
      ? JSON.parse(raw)
      : [{ operation: raw, library, version: "", authorization: "" }];
  const current = () =>
    libraryScope() === library && sessionStorage.getItem(key) === raw;
  const save = (rows: QuestionIntent[]) => {
    if (rows.length) sessionStorage.setItem(key, JSON.stringify(rows));
    else sessionStorage.removeItem(key);
  };
  await connect();
  if (!current()) throw Error("原请求已变化，请重新核对");
  for (const entry of pending) {
    if (entry.library !== library) throw Error("请回到原库核对问题");
    const receipt = await api(
      "/operations/" +
        encodeURIComponent(entry.operation) +
        "?library_epoch=" +
        encodeURIComponent(epoch),
      { cache: "no-store" },
      false,
    );
    if (!current()) throw Error("原请求已变化，请重新核对");
    if (
      receipt.state === "committed" &&
      (path === "/ai/organization/batches"
        ? receipt.result?.id
        : receipt.result?.request_id)
    ) {
      return {
        preview: null,
        async send() {
          if (!current()) throw Error("原请求已变化，请重新核对");
          save(pending.filter((p) => p.operation !== entry.operation));
          return receipt.result;
        },
      };
    }
    if (receipt.state !== "unknown") throw Error("问题回执待核对，未重发");
  }
  const allowed = () =>
    current() &&
    version &&
    boot.capabilities?.ai &&
    boot.capabilities.feature_state?.version === version &&
    boot.authorization_version === authorization;
  if (!allowed())
    throw Error(
      pending.length ? "原问题待核对，未重发" : "权限已变化，请刷新并重新确认",
    );
  if (pending.length) throw Error("原问题待核对，未重发");
  const operation = uid();
  const original = JSON.parse(
    JSON.stringify({
      ...data,
      library_id: boot.library_id,
      library_epoch: epoch,
      operation_id: operation,
      authorization_version: authorization,
    }),
  );
  const preview = await api<SendPreview>(
    "/ai/scope-preview",
    { method: "POST", body: JSON.stringify(original), signal },
    false,
  );
  if (!allowed()) throw Error("权限已变化，请重新确认");
  if (!preview.confirmation || !preview.expires || !preview.previews?.length)
    throw Error("预览不可用，已保留输入");
  const send = async () => {
    if (signal?.aborted) throw new DOMException("已停止", "AbortError");
    if (!allowed() || !isOnline()) throw Error("连接或权限已变化，请重新确认");
    const rows = [{ operation, library, version, authorization }, ...pending];
    save(rows);
    const clear = () => {
      if (sessionStorage.getItem(key) === JSON.stringify(rows)) save(pending);
    };
    try {
      // 已刷新过授权，禁用通用的 CSRF 自动重试，避免在换证后重送原号。
      const result = await api(
        path,
        {
          method: "POST",
          body: JSON.stringify({
            ...original,
            confirmation: preview.confirmation,
            expires: preview.expires,
          }),
        },
        false,
      );
      if (
        !(path === "/ai/organization/batches"
          ? result?.id
          : result?.request_id) ||
        libraryScope() !== library
      )
        throw Error();
      clear();
      return result;
    } catch (error) {
      const status = (error as { status?: number }).status;
      if (status && status < 500 && status !== 408) {
        clear();
        throw error;
      }
      throw Error("原问题待核对，再次提交相同输入时会先查原回执。");
    }
  };
  return { preview, send };
}

// Keep the same operation after an uncertain response; a retry recovers its receipt.
export async function writeRecoverable(
  path: string,
  data: object,
  context: string,
  delivery?: DeliveryOptions,
) {
  if (!boot) await connect();
  const key = `gulunote.request.${JSON.stringify([boot.library_epoch, path, context, data])}`;
  if (path === "/ai/questions") return submitAI(key, data, path, delivery);
  const operation = sessionStorage.getItem(key) || uid();
  sessionStorage.setItem(key, operation);
  try {
    const result = await write(path, { ...data, operation_id: operation });
    sessionStorage.removeItem(key);
    return result;
  } catch (e) {
    const status = (e as { status?: number }).status;
    if (status && status < 500) sessionStorage.removeItem(key);
    throw e;
  }
}
async function all(path: string) {
  let rows: any[] = [];
  let cursor = "";
  do {
    const r = await api(
      path +
        (path.includes("?") ? "&" : "?") +
        "limit=100" +
        (cursor ? "&cursor=" + encodeURIComponent(cursor) : ""),
    );
    rows.push(...r.items);
    cursor = r.next_cursor || "";
  } while (cursor);
  return rows;
}
export function loadServer(): Promise<LibraryData> {
  if (!refreshing)
    refreshing = fetchServer()
      // 后台同步可能在全量读取期间推进水位。与 synchronize 一样按新水位重读一次，
      // 已成功的操作不再被误报为失败；再次冲突时仍如实报告。
      .catch((error) => {
        if (error instanceof SnapshotChanged) return fetchServer();
        throw error;
      })
      .catch(async (error) => {
        // A connection can fail after bootstrap too. Only reuse this library's cache.
        const cached = isNetworkError(error) ? await migrateCache() : undefined;
        if (!cached || cached.epoch !== boot?.library_epoch) throw error;
        state = { ...cached.data, listingGeneration: undefined };
        applied = {
          library: boot.library_id,
          epoch: cached.epoch,
          cursor: cached.cursor || "",
        };
        online = false;
        syncNotice = "当前使用浏览器缓存，修改将在连接恢复后同步";
        return state;
      })
      .finally(() => {
        refreshing = undefined;
      });
  return refreshing;
}
async function fetchServer(): Promise<LibraryData> {
  const cached = await migrateCache();
  try {
    await connect();
  } catch (e) {
    const db = await local;
    if (!cached) throw e;
    boot = {
      ...(await db.get("state", "bootstrap")),
      library_epoch: cached.epoch,
    };
    state = { ...cached.data, listingGeneration: undefined };
    applied = {
      library: boot.library_id,
      epoch: cached.epoch,
      cursor: cached.cursor || "",
    };
    online = false;
    syncNotice = "当前使用浏览器缓存，修改将在连接恢复后同步";
    return state;
  }
  const scope = boot;
  const roots = boot.sections;
  const epoch = boot.library_epoch,
    library = boot.library_id;
  const prior = await sharedCursor(epoch);
  const bodies: Pick<LibraryData, "notes" | "assets" | "versions"> = {
    notes: [],
    assets: [],
    versions: [],
  };
  const partial =
    boot.capabilities.lazy_notes && boot.capabilities.note_recovery_v1;
  const nextFolders = new Map();
  const fs: Folder[] = [];
  async function walk(parent: string, section: Section, root: string) {
    for (const f of await all(`/folders/${parent}/children`)) {
      nextFolders.set(f.id, f);
      fs.push({
        id: f.id,
        name: f.name,
        section,
        parentId: f.parent_id === root ? null : f.parent_id,
      });
      await walk(f.id, section, root);
    }
  }
  let nextTags: any[];
  let catalog: any;
  if (boot.capabilities.lazy_notes) {
    catalog = await api(
      partial ? "/sync/catalog?partial=true" : "/sync/catalog",
    );
    if (partial) checkListing(catalog, boot);
    for (const f of catalog.folders) {
      nextFolders.set(f.id, f);
      const r = roots.find((r: any) => r.id === f.section_id);
      fs.push({
        id: f.id,
        name: f.name,
        section: r.code,
        parentId: f.parent_id === r.root_folder_id ? null : f.parent_id,
        revision: String(f.revision),
        treeRevision: boot.tree_revision,
        libraryEpoch: epoch,
      });
    }
    nextTags = catalog.tags;
  } else {
    for (const r of roots)
      await walk(r.root_folder_id, r.code, r.root_folder_id);
    nextTags = (await api("/tags")).items;
  }
  const ns: Note[] = [],
    vs: LibraryData["versions"] = [],
    assets: LibraryData["assets"] = [];
  const pins: OfflinePin[] =
    (await (await local).get("state", "offline_pins")) || [];
  const pinned = new Set<string>();
  const basePath = boot.capabilities.lifecycle
    ? "/notes?include_archived=true"
    : "/notes";
  const headers: any[] = [];
  if (partial) {
    const query = basePath + (basePath.includes("?") ? "&" : "?");
    const first = await api(query + "limit=30");
    checkListing(first, boot);
    const byId = new Map<string, any>();
    for (const h of first.items) byId.set(h.id, h);
    if (hydrated.size) {
      const extra = await api(
        query + "limit=50&note_ids=" + [...hydrated].slice(-50).join(","),
      );
      checkListing(extra, boot);
      for (const h of extra.items) byId.set(h.id, h);
    }
    for (const pin of pins) {
      const section = roots.find((r: any) => r.code === pin.section);
      if (!section) continue;
      for (const h of await all(
        query +
          "section_id=" +
          section.id +
          (pin.folderId ? "&under=" + encodeURIComponent(pin.folderId) : ""),
      )) {
        pinned.add(h.id);
        byId.set(h.id, h);
      }
    }
    headers.push(...byId.values());
  } else {
    headers.push(...(await all(basePath)));
    for (const h of headers)
      if (
        pins.some((p) =>
          p.folderId
            ? descendants(fs, p.folderId).has(h.folder_id)
            : roots.some(
                (r: any) =>
                  r.code === p.section && r.root_folder_id === h.folder_id,
              ) ||
              fs.some((f) => f.id === h.folder_id && f.section === p.section),
        )
      )
        pinned.add(h.id);
  }
  const headerMap = new Map<string, any>(headers.map((h: any) => [h.id, h]));
  const previousMap = new Map(state?.notes.map((n) => [n.id, n]) || []);
  const keepLoaded = new Set(hydrated);
  const index: BodyIndex =
    (await (await local).get("state", "body_index:" + epoch)) || {};
  if (boot.capabilities.lazy_notes) {
    appendBundle(
      {
        notes: headers.map((h: any) => ({ ...h, markdown: "" })),
        versions: [],
        assets: catalog.assets,
      },
      roots,
      ns,
      vs,
      assets,
      nextFolders,
      epoch,
    );
    for (const [position, n] of ns.entries()) {
      const h = headerMap.get(n.id);
      n.excerpt = h.excerpt || "";
      n.bodyLoaded = false;
      n.contentHash = h.content_hash;
      n.cached = cacheMatches(n, index[n.id]);
      const candidate = previousMap.get(n.id);
      const previous =
        candidate &&
        candidate.libraryEpoch === epoch &&
        candidate.bodyLoaded !== false
          ? candidate
          : undefined;
      if (pinned.has(n.id)) {
        // Reuse the same package a cold open would accept. A previously
        // loaded row can have a stale grant even at an identical revision.
        if (previous) keepLoaded.add(n.id);
        const saved = n.cached ? await pinBundle(n, scope) : undefined;
        n.cached = !!saved;
        if (saved && keepLoaded.has(n.id)) {
          ns[position] = { ...saved.note, cached: true };
          if (partial) assets.push(...saved.assets);
          vs.push(...saved.versions);
        }
        continue;
      }
      if (
        previous &&
        previous.contentHash === n.contentHash &&
        previous.revision === n.revision
      ) {
        n.origin = previous.origin;
        n.treeRevision = previous.treeRevision;
        n.tagIds = previous.tagIds;
        n.tags = previous.tags;
        n.body = previous.body;
        n.bodyLoaded = true;
        if (partial)
          assets.push(...state.assets.filter((a) => a.noteId === n.id));
        vs.push(...state.versions.filter((v) => v.noteId === n.id));
      }
    }
  } else {
    for (let offset = 0; offset < headers.length; offset += 50)
      appendBundle(
        await api(
          "/sync/note-bundles?include_versions=false&note_ids=" +
            headers
              .slice(offset, offset + 50)
              .map((h: any) => h.id)
              .join(","),
        ),
        roots,
        ns,
        vs,
        assets,
        nextFolders,
        epoch,
      );
  }
  const needed = boot.capabilities.lazy_notes
    ? ns
        .filter(
          (n) =>
            (pinned.has(n.id) && !n.cached) ||
            (hydrated.has(n.id) && n.bodyLoaded === false),
        )
        .map((n) => n.id)
    : [];
  for (let offset = 0; offset < needed.length; offset += 8) {
    const batch = await api(
      "/sync/note-bundles?include_versions=false&note_ids=" +
        needed.slice(offset, offset + 8).join(","),
    );
    const loaded: Note[] = [],
      versions: LibraryData["versions"] = [],
      aa: LibraryData["assets"] = [];
    appendBundle(batch, roots, loaded, versions, aa, nextFolders, epoch);
    const requested = needed.slice(offset, offset + 8);
    const repair = { notes: loaded, versions, assets: aa };
    const incomplete = "未取回全部同修订正文，请重新固定离线缓存";
    if (loaded.length !== requested.length) throw Error(incomplete);
    for (const id of requested) {
      const header = ns.find((n) => n.id === id);
      if (!header) throw Error(incomplete);
      if (pinned.has(id)) {
        if (!(await pinBundle(header, scope, repair))) throw Error(incomplete);
      } else {
        const row = loaded.find((n) => n.id === id);
        if (!row || !completeBody(row, header, boot)) throw Error(incomplete);
      }
    }
    bodies.notes.push(...loaded);
    bodies.assets.push(...aa);
    bodies.versions.push(...versions);
    for (const n of loaded) {
      const at = ns.findIndex((h) => h.id === n.id);
      if (at >= 0) {
        ns[at].cached = true;
        if (keepLoaded.has(n.id)) {
          ns[at] = n;
          if (partial) assets.push(...aa.filter((a) => a.noteId === n.id));
          vs.push(...versions.filter((v) => v.noteId === n.id));
        }
      }
    }
  }
  // 目录已给出同步起点。并行读取独立数据，仍在写入缓存前复核资料库世代。
  const [taskPage, nextSettings, device] = await Promise.all([
    api("/tasks?limit=100"),
    api("/settings"),
    readDevice(),
  ]);
  const tasks = taskPage.items.map(readTask);
  const taskScope = { library_id: library, library_epoch: epoch };
  const settingsRevision = Object.values(
    nextSettings as Record<string, { revision: string }>,
  )
    .reduce((n, v) => n + BigInt(v.revision), 0n)
    .toString();
  const nextState = {
    listingGeneration: partial ? ++listingGeneration : undefined,
    openedBranches: catalog?.opened,
    notes: ns,
    folders: fs,
    tasks,
    taskScope,
    taskCursor: taskPage.next_cursor,
    taskTotal: taskPage.total,
    taskListRevision: taskPage.list_revision,
    assets,
    versions: vs,
    preferences: {
      ...defaultPreferences,
      ...device,
      settingsRevision,
      settingsScope: libraryScope(),
      retentionDays: nextSettings.trash_retention_days?.value ?? 0,
      captureEnabled: nextSettings.capture_enabled?.value ?? false,
      periodEnabled: nextSettings.period_enabled?.value ?? false,
      inlineTodosEnabled: nextSettings.inline_todos_enabled?.value ?? false,
      projectsEnabled: nextSettings.projects_enabled?.value ?? false,
      templatesEnabled: nextSettings.templates_enabled?.value ?? false,
      clipsEnabled: nextSettings.clips_enabled?.value ?? false,
      viewsEnabled: nextSettings.views_enabled?.value ?? false,
      reportsEnabled: nextSettings.reports_enabled?.value ?? false,
      remindersEnabled: nextSettings.reminders_enabled?.value ?? false,
      focusEnabled: nextSettings.focus_enabled?.value ?? false,
      habitsEnabled: nextSettings.habits_enabled?.value ?? false,
      writingEnabled: nextSettings.writing_enabled?.value ?? false,
      occasionsEnabled: nextSettings.occasions_enabled?.value ?? false,
      handoffEnabled: nextSettings.handoff_enabled?.value ?? false,
      wordHistoryEnabled: nextSettings.word_history_enabled?.value ?? false,
      activityHistoryEnabled: nextSettings.activity_history_enabled?.value ?? false,
      aiEnabled: nextSettings.ai_enabled?.effective ?? false,
      automationEnabled: nextSettings.automation_enabled?.value ?? false,
      historyLimit: nextSettings.version_limit.value,
      attachmentLimit: nextSettings.attachment_max_bytes.value / 1048576,
      timezone: nextSettings.timezone?.value || "Asia/Shanghai",
      videoExtensions: nextSettings.video_extensions?.value || [
        ".mp4",
        ".webm",
      ],
    },
  };
  if ((await connect()).library_epoch !== epoch)
    throw Error("知识库已切换，请重新加载");
  if (
    boot.library_id !== library ||
    (catalog?.library_epoch && catalog.library_epoch !== epoch)
  )
    throw Error("目录世代已改变");
  if (
    pinned.size &&
    (scope.authorization_version !== boot.authorization_version ||
      scope.capabilities.note_recovery_v1 !==
        boot.capabilities.note_recovery_v1)
  )
    throw Error("固定期间授权已变化，请重新核对离线缓存");
  const start = prior || catalog?.start_cursor || "";
  await rememberBodies(
    boot.capabilities.lazy_notes ? bodies : nextState,
    epoch,
    {
      library,
      prior,
      cursor: !prior ? start : undefined,
      data: nextState,
      partial,
      prune: !partial,
    },
  );
  applied = { epoch, library, cursor: start };
  folderHeads = nextFolders;
  tags = nextTags;
  settings = nextSettings;
  state = nextState;
  sanitizeKnowledgeCache(state, epoch);
  return state;
}

export async function readAssetInfo(id: string) {
  const scope = recoveryScope();
  const item = await api<{
    id: string;
    owner_note_id: string | null;
    original_name: string;
    mime: string;
  }>("/assets/" + encodeURIComponent(id));
  if (item.id !== id || scope !== recoveryScope())
    throw Error("资料库或附件已变化，请重新粘贴。");
  return {
    noteId: item.owner_note_id,
    name: item.original_name,
    type: item.mime,
  };
}

function appendBundle(
  batch: any,
  roots: any[],
  ns: Note[],
  vs: LibraryData["versions"],
  assets: LibraryData["assets"],
  folderMap: Map<string, any> = folderHeads,
  epoch: string = boot.library_epoch,
) {
  for (const a of batch.assets)
    assets.push({
      id: a.id,
      noteId: a.owner_note_id,
      name: a.original_name,
      type: a.mime,
      size: a.bytes,
      createdAt: a.created_at,
      url: `/api/v1/assets/${a.id}/download`,
    });
  for (const v of batch.versions)
    vs.push({
      id: v.id,
      noteId: v.note_id,
      title: v.title,
      body: v.markdown,
      createdAt: v.created_at,
    });
  for (const n of batch.notes) {
    const f = folderMap.get(n.folder_id);
    const root = roots.find((r: any) => r.root_folder_id === n.folder_id);
    const section =
      root?.code ||
      roots.find((r: any) => r.id === (n.section_id || f?.section_id))?.code ||
      state?.folders.find((f) => f.id === n.folder_id)?.section;
    ns.push({
      id: n.id,
      libraryEpoch: epoch,
      origin:
        n.library_epoch === epoch && n.library_id === boot.library_id
          ? proof(n)
          : undefined,
      note_type: n.note_type,
      remark: n.remark,
      next_step: n.next_step,
      tagIds: n.tag_ids,
      treeRevision: n.tree_revision,
      title: n.title,
      body: n.markdown,
      bodyLoaded: true,
      cached: true,
      contentHash: n.content_hash,
      excerpt: n.excerpt,
      archivedAt: n.archived_at,
      section,
      folderId: root ? null : n.folder_id,
      tags: n.tags || [],
      pinned: n.is_pinned,
      favorite: n.is_favorite,
      revision: n.revision,
      createdAt: n.created_at,
      updatedAt: n.updated_at,
    });
  }
}
type WindowCommit = {
  mergeTasks?: (data: LibraryData) => LibraryData;
  tree?: boolean;
  cursor: string;
  prior: string;
  library: string;
  epoch: string;
};
async function refreshNotes(
  ids: string[],
  window?: WindowCommit,
  creation?: Origin,
) {
  if (!state) {
    const loaded = await loadServer();
    if (!creation) return loaded;
  }
  const epoch = boot.library_epoch;
  const library = boot.library_id;
  let expected = window?.prior ?? (await sharedCursor(epoch));
  if (!window && !synchronizing && applied?.cursor !== expected) {
    await synchronize();
    expected = await sharedCursor(epoch);
    if (
      applied?.cursor !== expected ||
      boot.library_epoch !== epoch ||
      boot.library_id !== library
    )
      throw new SnapshotChanged("同步水位已变化，请重试");
  }
  const previous = new Map(state.notes.map((n) => [n.id, n]));
  const unique = [...new Set(ids)];
  const notes: Note[] = [],
    versions: LibraryData["versions"] = [],
    assets: LibraryData["assets"] = [];
  for (let offset = 0; offset < unique.length; offset += 50) {
    const batch = await api(
      "/sync/note-bundles?include_versions=false&note_ids=" +
        unique.slice(offset, offset + 50).join(","),
    );
    appendBundle(
      batch,
      boot.sections,
      notes,
      versions,
      assets,
      folderHeads,
      epoch,
    );
  }
  // A creation may complete only on an actual read of that ID. Never infer
  // visibility from an old header, an empty response or an offline snapshot.
  if (
    creation &&
    (notes.length !== 1 ||
      notes[0].id !== ids[0] ||
      !completeBody(notes[0], notes[0], creation) ||
      notes[0].origin?.authorization_version !== creation.authorization_version)
  )
    throw Error("无法核对新笔记的在线读取结果");
  const received = new Map(notes.map((n) => [n.id, n]));
  const missing = unique.filter((id) => !received.has(id));
  const removed: string[] = [];
  for (let i = 0; i < missing.length; i += 100) {
    const part = missing.slice(i, i + 100);
    const checked = await api(
      "/sync/entities?note_ids=" + part.map(encodeURIComponent).join(","),
    );
    for (const id of part) {
      if (!checked.items.some((r: any) => r.id === id && r.state === "deleted"))
        throw Error("部分正文尚未取回，稍后重新同步");
      removed.push(id);
    }
  }
  const current = await connect();
  if (creation) checkScope(current, creation);
  if (
    current.library_epoch !== epoch ||
    current.library_id !== library ||
    (window && (window.epoch !== epoch || window.library !== library))
  )
    throw Error("知识库已切换，请重新加载；没有应用旧正文。");
  const visible = new Map(state.notes.map((n) => [n.id, n]));
  const selected = new Set<string>();
  for (const id of unique) {
    const incoming = received.get(id),
      latest = visible.get(id);
    if (!incoming) {
      if (latest !== previous.get(id))
        throw Error("笔记状态已变化，请重新同步");
    } else {
      if (
        !incoming.origin ||
        incoming.origin.library_id !== library ||
        incoming.origin.library_epoch !== epoch
      )
        throw Error("缺少同版正文凭据，请重新同步");
      if (!latest && previous.has(id))
        throw Error("笔记状态已变化，请重新同步");
      if (
        latest &&
        (BigInt(latest.revision) > BigInt(incoming.revision) ||
          (latest !== previous.get(id) &&
            latest.bodyLoaded !== false &&
            latest.origin &&
            latest.revision === incoming.revision))
      ) {
        if (latest.bodyLoaded === false || !latest.origin)
          throw Error("已有更新的笔记，请重新同步");
        continue;
      }
    }
    selected.add(id);
  }
  const patch = {
    notes: notes.filter((n) => selected.has(n.id)),
    versions: versions.filter((v) => selected.has(v.noteId)),
    assets: assets.filter((a) => selected.has(a.noteId)),
  };
  let cached = true;
  try {
    await rememberBodies(patch, epoch, {
      data: state,
      removed,
      library,
      cursor: window?.cursor,
      prior: expected,
      patch: true,
      covered: window
        ? unique.filter((id) => !selected.has(id)).map((id) => visible.get(id)!)
        : [],
      tree: window?.tree,
      mergeTasks: window?.mergeTasks,
    });
  } catch (e) {
    if (e instanceof SnapshotChanged) throw e;
    syncNotice =
      "正文已从服务读取，但浏览器缓存写入失败；请先不要离线，检查可用存储空间。";
    if (window) throw e;
    cached = false;
  }
  if (boot.library_epoch !== epoch || boot.library_id !== library)
    throw Error("知识库已切换，请重新读取");
  // Loading the body of an unchanged row must not reset paging or scroll.
  const listingChanged =
    window?.tree ||
    removed.length > 0 ||
    patch.notes.some((n) => visible.get(n.id)?.revision !== n.revision);
  // No uncommitted window may become the module's visible state.
  state = {
    ...(window?.mergeTasks?.(state) ?? state),
    listingGeneration:
      state.listingGeneration && listingChanged
        ? ++listingGeneration
        : state.listingGeneration,
    notes: [
      ...state.notes.filter((n) => !selected.has(n.id)),
      ...patch.notes.map((n) => ({ ...n, cached })),
    ],
    versions: [
      ...state.versions.filter((v) => !selected.has(v.noteId)),
      ...patch.versions,
    ],
    assets: [
      ...state.assets.filter((a) => !selected.has(a.noteId)),
      ...patch.assets,
    ],
  };
  if (window) applied = { library, epoch, cursor: window.cursor };
  return state;
}

// 后台同步可能在读回时推进缓存。只重读同一篇笔记，不重放创建请求。
async function readBackNote(id: string, creation?: Origin) {
  try {
    return await refreshNotes([id], undefined, creation);
  } catch (error) {
    if (!(error instanceof SnapshotChanged)) throw error;
    await synchronize();
    if (creation) checkScope(boot, creation);
    return refreshNotes([id], undefined, creation);
  }
}

export async function ensureServerNote(
  id: string,
  force = false,
): Promise<LibraryData> {
  if (refreshing) await refreshing;
  const note = state?.notes.find((n) => n.id === id);
  if (!note && !state?.listingGeneration) throw Error("这篇笔记不存在或已删除");
  hydrated.delete(id);
  hydrated.add(id);
  while (hydrated.size > 12) {
    const evicted = hydrated.values().next().value!;
    hydrated.delete(evicted);
    state = {
      ...state,
      notes: state.notes.map((n) =>
        n.id === evicted ? { ...n, body: "", bodyLoaded: false } : n,
      ),
      versions: state.versions.filter((v) => v.noteId !== evicted),
    };
  }
  if (!force && note && note.bodyLoaded !== false && note.origin) return state;
  try {
    const result = await readBackNote(id);
    if (!result.notes.some((n) => n.id === id && n.bodyLoaded !== false))
      throw Error("正文当前无法读取，请刷新目录核对");
    return result;
  } catch (e) {
    if (!note) throw e;
    const scope = boot;
    const saved = isNetworkError(e)
      ? await offlineBody(note, scope)
      : undefined;
    if (
      !saved ||
      boot.library_id !== scope.library_id ||
      boot.library_epoch !== scope.library_epoch ||
      boot.authorization_version !== scope.authorization_version ||
      state.notes.find((n) => n.id === id) !== note
    )
      throw Error("当前版本的正文尚未缓存，请联网后打开；没有写入空白内容。");
    state = {
      ...state,
      notes: state.notes.map((n) =>
        n.id === id ? { ...saved.note, bodyLoaded: true, cached: true } : n,
      ),
      versions: [
        ...state.versions.filter((v) => v.noteId !== id),
        ...saved.versions,
      ],
      assets: saved.assets.length
        ? [...state.assets.filter((a) => a.noteId !== id), ...saved.assets]
        : state.assets,
    };
    return state;
  }
}
export async function offlinePins(): Promise<OfflinePin[]> {
  return (await local).get("state", "offline_pins").then((p) => p || []);
}
export async function pinOfflineFolder(
  section: string,
  folderId: string | null,
) {
  try {
    await connect();
  } catch {
    throw Error("固定离线缓存需要先连接本机服务；已有缓存仍可阅读。");
  }
  const db = await local;
  const pins: OfflinePin[] = (await db.get("state", "offline_pins")) || [];
  const next = pins.some(
    (p) => p.section === section && p.folderId === folderId,
  )
    ? pins
    : [...pins, { section, folderId }];
  await db.put("state", next, "offline_pins");
  try {
    // An earlier listing may already have read the old pin set.
    if (refreshing) await refreshing;
    const data = await loadServer();
    if (!online) throw Error("缓存尚未完成，连接已中断。请联网后重试。");
    return data;
  } catch (e) {
    await db.put("state", pins, "offline_pins");
    throw e;
  }
}
export async function unpinOfflineFolder(
  section: string,
  folderId: string | null,
) {
  const db = await local;
  const pins: OfflinePin[] = (await db.get("state", "offline_pins")) || [];
  await db.put(
    "state",
    pins.filter((p) => p.section !== section || p.folderId !== folderId),
    "offline_pins",
  );
}
const root = (section: string) =>
  boot.sections.find((r: any) => r.code === section).root_folder_id;
function identity(origin: Origin) {
  const { library_id, library_epoch, authorization_version, edit_token } =
    origin;
  return { library_id, library_epoch, authorization_version, edit_token };
}
async function receipt(body: any) {
  const answer = await api(
    "/operations/" + body.operation_id + "?library_epoch=" + body.library_epoch,
    {},
    false,
  );
  return answer.state === "committed" ? answer.result : undefined;
}
async function submit(
  path: string,
  method: string,
  body: any,
  wasSent = false,
) {
  const request = () =>
    api(path, { method, body: JSON.stringify(body) }, false);
  if (wasSent) {
    const known = await receipt(body);
    if (known) return known;
  }
  try {
    return await request();
  } catch (e) {
    const error = e as { status?: number; code?: string };
    if (error.status && error.status < 500 && error.code !== "CSRF_FAILED")
      throw e;
    const current = await connect();
    checkScope(current, body);
    return (await receipt(body)) ?? request();
  }
}
function originalNote(note?: Note) {
  if (
    !note?.origin ||
    note.bodyLoaded === false ||
    note.libraryEpoch !== note.origin.library_epoch ||
    String(note.revision) !== note.origin.base_revision ||
    note.contentHash !== note.origin.base_content_hash
  )
    throw Error("请打开笔记详情，核对后重新选择");
  return note.origin;
}
export async function previewRestore(note: Note, versionId: string) {
  const origin = originalNote(note);
  await assertSettled(note.id, origin);
  checkScope(await connect(), origin);
  return submit("/notes/" + note.id + "/restore-preview", "POST", {
    ...identity(origin),
    operation_id: uid(),
    version_id: versionId,
    current_revision: origin.base_revision,
  });
}
async function property(
  c: Extract<Command, { type: "note.meta" | "note.rename" }>,
) {
  const note = c.original,
    origin = originalNote(note);
  if (!note || note.id !== c.id) throw Error("请重新打开笔记");
  const base = {
    ...identity(origin),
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
  if (patch.tags) {
    if (!note.tagIds || note.tagIds.length !== note.tags.length)
      throw Error("请重新读取标签");
    fields.remove_tag_ids = note.tagIds.filter(
      (_, i) => !patch.tags!.includes(note.tags[i]),
    );
    fields.new_tag_names = patch.tags.filter((t) => !note.tags.includes(t));
  }
  await assertSettled(c.id, origin);
  checkScope(await connect(), origin);
  await submit(url + "/metadata", "PATCH", { ...base, ...fields });
}

const creating = new Map<string, Promise<{ id: string; data: LibraryData }>>();
export function createOnce(note: Note) {
  const { library_id, library_epoch, authorization_version } = boot;
  const params = {
    library_id,
    library_epoch,
    authorization_version,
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
      const slot =
        "gulunote.create." +
        (await checksum(
          new Blob([
            JSON.stringify([
              note.section,
              note.folderId || null,
              params.title,
              params.markdown,
            ]),
          ]),
        ));
      const saved = sessionStorage.getItem(slot);
      const proof = saved
        ? JSON.parse(saved)
        : {
            library_id,
            library_epoch,
            authorization_version,
            folder_id: params.folder_id,
            operation_id: uid(),
          };
      const current = await connect();
      checkScope(current, params as unknown as Origin);
      checkScope(current, proof);
      if (proof.folder_id !== params.folder_id || !proof.operation_id)
        throw Error("未确认的新建目标已变化，请核对后另建");
      if (!proof.created_id) {
        const body = { ...params, operation_id: proof.operation_id };
        sessionStorage.setItem(slot, JSON.stringify(proof));
        const result = await submit("/notes", "POST", body, !!saved);
        if (
          result.library_id !== library_id ||
          result.library_epoch !== library_epoch ||
          typeof result.id !== "string" ||
          !result.id
        )
          throw Error("知识库已变化");
        proof.created_id = result.id;
        sessionStorage.setItem(slot, JSON.stringify(proof));
      }
      const id: string = proof.created_id;
      try {
        const data = await readBackNote(id, proof);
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
    const saved = persist(
      c.session,
      { title: c.title, body: c.body },
      c.manual,
    );
    const session = c.session,
      seq = session.seq;
    return saved.then(async (id) => {
      const db = await local;
      if (sending) await sending;
      if (await db.get("outbox", id!)) await flush();
      const remaining = await db.get("outbox", id!);
      if (remaining)
        throw Error(remaining.blocked_reason || "请先处理前一笔未确认的保存");
      await requireReceipt(session, id!, seq);
      return refreshNotes([c.id]);
    });
  }
  const operation = commands.catch(() => {}).then(() => applyServer(c));
  commands = operation;
  return operation;
}
async function applyServer(c: Exclude<Command, { type: "note.content" }>) {
  if (refreshing) await refreshing;
  if (!boot) await connect();
  const id = "id" in c ? c.id : "";

  switch (c.type) {
    case "note.rename":
    case "note.meta":
      await property(c);
      return refreshNotes([id]);
    case "folder.save": {
      const f = c.folder;
      const old = folderHeads.get(f.id);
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
          if (
            contents.length &&
            !(await ask({
              title: "移动文件夹",
              message: `将「${f.name}」连同其中内容一起移动。`,
              detail: ["包含 " + contents.join("、")],
              confirm: "移动",
            }))
          )
            throw cancelled("已取消移动");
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
      if (
        (kind === "folders" || related.length) &&
        !(await ask({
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
        }))
      )
        throw cancelled("已取消回收");
      await write("/" + kind + "/" + id + "/trash", {
        ...scope,
        expected_revision: preview.expected_revision,
        preview_token: preview.preview_token,
      });
      break;
    }
    case "history.restore": {
      const origin = originalNote(c.original);
      await assertSettled(id, origin);
      if (!c.token || c.original?.id !== id) throw Error("请先预览恢复");
      checkScope(await connect(), origin);
      await submit("/notes/" + id + "/restore", "POST", {
        ...identity(origin),
        operation_id: uid(),
        current_revision: origin.base_revision,
        preview_token: c.token,
        version_id: c.versionId,
      });
      return refreshNotes([id]);
    }
    case "asset.delete": {
      const a = state.assets.find((a) => a.id === id)!;
      const n = c.note;
      if (!n.origin || n.id !== a.noteId) throw Error("请重新打开原笔记");
      checkScope(boot, n.origin);
      await write(`/notes/${a.noteId}/assets/${id}/detach`, {
        ...identity(n.origin),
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
      const ids = new Set(state.tasks.map((t) => t.id));
      state = {
        ...state,
        tasks: [...state.tasks, ...tasks.filter((t: Task) => !ids.has(t.id))],
        taskCursor: page.next_cursor,
      };
      return state;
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
      if (refreshing) await refreshing;
      if (c.type === "task.create") aliases.set(c.task.id, row.id);
      if (!sameScope(scope, boot))
        throw Error("知识库已变化，请先核对原库回执。");
      // 原号确认成功与采用哪个版本分开。撤销只能使用原回执，不能借用本页较新行。
      if (panel) panel.confirmed = readTask(row);
      state = mergeTask(state, row, !!panel);
      if (c.type === "task.create" && state.taskTotal !== undefined)
        state.taskTotal++;
      const shared = await rememberBodies(
        { notes: [], versions: [], assets: [] },
        scope!.library_epoch,
        {
          data: state,
          library: scope!.library_id,
          patch: true,
          mergeTasks: (data) => mergeTask(data, row, !!panel),
        },
      ).catch(() => {
        syncNotice = "事项写入已确认，本机缓存未更新。";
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
          syncNotice = "其他页面已修改相同的设备偏好，已保留较新值。";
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
        syncNotice = "设置已保存，历史清理请查看后台任务";
      break;
    }
    default:
      throw Error("此功能尚未接入真实服务");
  }
  return loadServer();
}
let sending: Promise<number> | undefined;
export function flush() {
  if (sending) return sending;
  sending = sendAll().finally(() => {
    sending = undefined;
  });
  return sending;
}
async function sendAll() {
  const db = await local;
  if (!(await db.count("outbox"))) return 0;
  const token = uid();
  let sent = 0;
  const keys = (await db.getAll("outbox"))
    .sort(
      (a, b) =>
        a.created_at - b.created_at ||
        Number(a.body?.client_seq) - Number(b.body?.client_seq),
    )
    .map((op) => op.operation_id);
  try {
    for (const id of keys) {
      const boot = await connect();
      const tx = db.transaction(["state", "outbox"], "readwrite");
      const state = tx.objectStore("state"),
        queue = tx.objectStore("outbox");
      const stored = await queue.get(id);
      if (!stored || stored.blocked_reason) continue;
      if (stored.after) {
        const parent = await queue.get(stored.after);
        if (
          !parent ||
          parent.key !== stored.key ||
          parent.note_id !== stored.note_id ||
          parent.body?.writer_id !== stored.body?.writer_id ||
          !(Number(parent.body?.client_seq) < Number(stored.body?.client_seq))
        ) {
          await queue.put({
            ...stored,
            blocked_reason: "前序保存已断开，请核对草稿",
          });
          await tx.done;
        }
        continue;
      }
      const lease = await state.get("sender");
      if (lease && lease.token !== token && lease.until > Date.now())
        throw Error("另一页面正在同步");
      try {
        checkScope(boot, stored.body);
        if (
          !stored.body?.edit_token ||
          !stored.body.base_content_hash ||
          stored.key !==
            [
              stored.body.library_epoch,
              stored.body.writer_id,
              stored.note_id,
            ].join(":") ||
          stored.body.operation_id !== id
        )
          throw Error("旧草稿已隔离");
      } catch (e) {
        await queue.put({ ...stored, blocked_reason: (e as Error).message });
        await tx.done;
        continue;
      }
      await state.put({ token, until: Date.now() + 90000 }, "sender");
      await queue.put({ ...stored, sent: true });
      await tx.done;
      try {
        const result = await submit(
          "/notes/" + stored.note_id + "/content",
          "PUT",
          stored.body,
          stored.sent,
        );
        await acknowledge(stored, result, token);
        sent++;
      } catch (e) {
        const error = e as Error & { status?: number };
        if (![403, 404, 409, 410, 422].includes(error.status || 0)) throw e;
        const block = db.transaction(["state", "outbox"], "readwrite");
        if (
          (await block.objectStore("state").get("sender"))?.token === token &&
          (await block.objectStore("outbox").get(id))
        )
          await block.objectStore("outbox").put({
            ...stored,
            sent: true,
            rejected:
              !stored.sent && [409, 410, 422].includes(error.status || 0),
            blocked_reason: error.message,
          });
        await block.done;
      }
    }
    return sent;
  } finally {
    const release = db.transaction("state", "readwrite");
    if ((await release.store.get("sender"))?.token === token)
      await release.store.delete("sender");
    await release.done;
  }
}
export async function pending() {
  return (await local).count("outbox");
}
export async function draftPut(
  id: string,
  title: string,
  body: string,
  epoch?: string,
) {
  if (!boot) boot = await (await local).get("state", "bootstrap");
  if (!boot) throw Error("无法确定知识库身份");
  await (
    await local
  ).put(
    "drafts",
    { title, body, updatedAt: Date.now() },
    (epoch || boot.library_epoch) + ":" + writer + ":" + id,
  );
}
export async function draftGet(id: string, epoch?: string) {
  if (!boot) boot = await (await local).get("state", "bootstrap");
  if (!boot) return undefined;
  epoch ||= boot.library_epoch;
  const db = await local;
  const own = await db.get("drafts", epoch + ":" + writer + ":" + id);
  if (own) return { ...own, key: epoch + ":" + writer + ":" + id };
  const tx = db.transaction("drafts");
  const keys = await tx.store.getAllKeys();
  const values = await tx.store.getAll();
  const recovered = values
    .map((d, i) => ({ ...d, key: String(keys[i]) }))
    .filter(
      (_, i) =>
        String(keys[i]).startsWith(epoch + ":") &&
        String(keys[i]).endsWith(":" + id) &&
        (!values[i].origin?.library_id ||
          values[i].origin.library_id === boot.library_id),
    )
    .sort((a, b) => b.updatedAt - a.updatedAt)[0];
  return recovered ? { ...recovered, recovered: true } : undefined;
}
export async function draftClear(id: string, epoch?: string) {
  if (boot)
    await (
      await local
    ).delete("drafts", (epoch || boot.library_epoch) + ":" + writer + ":" + id);
}
export async function exportLocalDrafts() {
  const db = await local;
  return {
    drafts: await listDrafts(),
    outbox: await db.getAll("outbox"),
  };
}
export async function listDrafts(): Promise<
  Array<{
    key: string;
    seq?: number;
    title: string;
    body: string;
    updatedAt: number;
    epoch: string;
    noteId: string;
  }>
> {
  const db = await local;
  const tx = db.transaction("drafts");
  const keys = await tx.store.getAllKeys();
  const values = await tx.store.getAll();
  return values
    .map((d, i) => ({
      ...d,
      key: String(keys[i]),
      epoch: String(keys[i]).split(":")[0],
      noteId: String(keys[i]).split(":").at(-1)!,
    }))
    .sort((a, b) => b.updatedAt - a.updatedAt);
}

let synchronizing:
  | Promise<{ data?: LibraryData; pending: number; message: string }>
  | undefined;
export function synchronize() {
  if (synchronizing) return synchronizing;
  synchronizing = synchronizeOnce()
    .catch((error) => {
      if (!(error instanceof SnapshotChanged)) throw error;
      return synchronizeOnce();
    })
    .finally(() => {
      synchronizing = undefined;
    });
  return synchronizing;
}
async function synchronizeOnce() {
  await connect();
  const epoch = boot.library_epoch;
  const db = await local;
  const library = boot.library_id;
  if (!state || refreshing) await loadServer();
  if (!applied || applied.library !== library || applied.epoch !== epoch)
    await loadServer();
  if (
    !applied ||
    applied.library !== library ||
    applied.epoch !== epoch ||
    !online
  )
    throw Error("知识库已切换，请重新读取");
  const prior = await sharedCursor(epoch);
  // prior is only the transaction compare-and-set guard. Always query
  // from this document's last applied window, even after another tab won.
  const initial = applied.cursor;
  let cursor = initial;
  let window = "";
  let changed = !cursor;
  let full = changed,
    tree = false;
  const affected = new Set<string>();
  const affectedTasks = new Set<string>();
  for (;;) {
    const p = new URLSearchParams({ limit: "100" });
    if (cursor) p.set("cursor", cursor);
    if (window) p.set("window_token", window);
    let page;
    try {
      page = await api("/sync/changes?" + p);
    } catch (error) {
      if (
        ![
          "RESYNC_REQUIRED",
          "INVALID_CURSOR",
          "LIBRARY_EPOCH_CHANGED",
        ].includes((error as any).code)
      )
        throw error;
      await invalidateCursor(epoch, initial);
      const data = await loadServer();
      if (!online) throw error;

      return {
        data,
        pending: await pending(),
        message: "同步窗口已更新，已重新读取目录并保留本机草稿",
      };
    }
    changed ||= page.items.length > 0;
    for (const change of page.items) {
      if (change.entity_type === "task" && boot.capabilities.edit_token_v1)
        affectedTasks.add(change.entity_id);
      else if (change.entity_type === "note") affected.add(change.entity_id);
      else if (change.entity_type === "folder" && state.listingGeneration) {
        tree = true;
        if (change.action === "scope_invalidated") {
          const subtree = descendants(state.folders, change.entity_id);
          for (const n of state.notes)
            if (n.folderId && subtree.has(n.folderId) && n.bodyLoaded !== false)
              affected.add(n.id);
        }
      } else full = true;
    }
    cursor = page.next_cursor;
    window = page.window_token;
    if (!page.has_more) break;
  }
  for (const op of await db.getAll("outbox"))
    if (op.library_epoch === epoch) affected.add(op.note_id);
  const sent = await flush();
  if (!online || epoch !== boot.library_epoch || library !== boot.library_id)
    throw Error("连接或知识库已改变，稍后重新同步");
  if (changed || sent) {
    if (full) await loadServer();
    else if (tree) await openBranch("");
    if (!online || epoch !== boot.library_epoch || library !== boot.library_id)
      throw Error("知识库已切换，请重新同步");
    const savedNow = await db.get("state", "sync_cursor");
    if (!prior && savedNow?.epoch === epoch && savedNow.cursor) {
      if (applied.cursor !== savedNow.cursor)
        throw new SnapshotChanged("同步水位已变化");
      return { data: state, pending: await pending(), message: syncNotice };
    }
    const updates: { id: string; revision: string }[] = [];
    for (const id of affectedTasks) {
      const row = await api("/tasks/" + encodeURIComponent(id));
      if (
        row.id !== id ||
        !sameScope(row, { library_id: library, library_epoch: epoch })
      )
        throw Error("知识库已变化，请重新加载。");
      updates.push(row);
    }
    const mergeTasks = (data: LibraryData) => {
      for (const row of updates) {
        const current = data.tasks.find((t) => t.id === row.id);
        if (current && BigInt(current.revision!) >= BigInt(row.revision))
          continue;
        data = mergeTask(data, row);
      }
      return data;
    };
    await refreshNotes([...affected], {
      cursor,
      prior,
      library,
      epoch,
      tree,
      mergeTasks: updates.length ? mergeTasks : undefined,
    });
  } else if ((await sharedCursor(epoch)) !== prior)
    throw new SnapshotChanged("同步水位已变化");
  const data = state;
  const count = await pending();
  return {
    data: data || state,
    pending: count,
    message: count ? "存在待同步或已隔离的内容，请检查本机草稿" : syncNotice,
  };
}

export type UploadOptions = {
  slot?: UploadAnchor;
  signal?: AbortSignal;
  onProgress?: (sent: number, total: number) => void;
};
function uploadBody(
  id: string,
  file: File,
  epoch: string,
  options: UploadOptions,
) {
  return new Promise<void>((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    const abort = () => xhr.abort();
    const finish = (error?: Error) => {
      options.signal?.removeEventListener("abort", abort);
      error ? reject(error) : resolve();
    };
    if (options.signal?.aborted)
      return reject(new DOMException("上传已取消", "AbortError"));
    xhr.open("PUT", `/api/v1/uploads/${id}/body`);
    xhr.timeout = 300000;
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
    xhr.setRequestHeader("X-Library-Epoch", epoch);
    xhr.setRequestHeader("X-CSRF-Token", boot.csrf_token);
    xhr.upload.onprogress = (event) =>
      options.onProgress?.(event.loaded, file.size);
    xhr.onerror = () => finish(Error("上传中断，请检查连接后重试"));
    xhr.ontimeout = () => finish(Error("上传超时，请重试"));
    xhr.onabort = () => finish(new DOMException("上传已取消", "AbortError"));
    xhr.onload = () => {
      try {
        const body = JSON.parse(xhr.responseText);
        if (xhr.status < 200 || xhr.status >= 300 || !body.data)
          throw Error(body.error?.message || "上传失败");
        finish();
      } catch (error) {
        finish(error instanceof Error ? error : Error("上传响应无效"));
      }
    };
    options.signal?.addEventListener("abort", abort, { once: true });
    xhr.send(file);
  });
}
export async function uploadServer(
  noteId: string,
  file: File,
  epoch?: string,
  options: UploadOptions = {},
) {
  if (!boot) await connect();
  if (options.signal?.aborted)
    throw new DOMException("上传已取消", "AbortError");
  const libraryEpoch = epoch || boot.library_epoch;
  const slot =
    options.slot || anchor(file, libraryEpoch, noteId, uid(), 0, boot);
  if (
    slot.epoch !== libraryEpoch ||
    slot.noteId !== noteId ||
    slot.size !== file.size ||
    slot.name !== file.name
  )
    throw Error("文件与原上传位置不匹配");
  const { library_id, authorization_version } = slot;
  if (!library_id || !authorization_version)
    throw Error("旧上传缺少原库凭据，请重新选择文件");
  const scope = {
    library_id,
    library_epoch: libraryEpoch,
    authorization_version,
  };
  checkScope(await connect(), scope as Origin);
  const hash = await checksum(file);
  if (slot.hash && slot.hash !== hash) throw Error("原文件摘要不匹配");
  slot.hash = hash;
  if (!slot.uploadId) {
    const u = await submit("/uploads", "POST", {
      ...scope,
      operation_id: slot.id,
      ...(slot.edit_token
        ? { writer_id: slot.session, edit_token: slot.edit_token }
        : {}),
      note_id: noteId,
      category: file.type.startsWith("image/") ? "image" : "attachment",
      file_name: file.name,
      declared_mime: file.type || "application/octet-stream",
      expected_bytes: file.size,
    });
    slot.uploadId = u.upload_id;
    if (options.slot) {
      const tx = (await local).transaction("state", "readwrite");
      const key = "upload:" + slot.id,
        original = await tx.store.get(key);
      if (!original || original.resolution || original.session !== slot.session)
        throw Error("原上传已取消或已在处理");
      await tx.store.put(slot, key);
      await tx.done;
    }
  }
  const path = "/uploads/" + slot.uploadId;
  const status = () =>
    api(
      path +
        "?" +
        new URLSearchParams({
          library_id,
          library_epoch: libraryEpoch,
          note_id: noteId,
        }),
    );
  let current = await status();
  if (["created", "failed"].includes(current.state)) {
    try {
      await uploadBody(slot.uploadId!, file, libraryEpoch, options);
    } catch (e) {
      current = await status();
      if (!["received", "finalized"].includes(current.state)) throw e;
    }
    current = await status();
  }
  if (options.signal?.aborted)
    throw new DOMException("上传已取消", "AbortError");
  if (
    !["received", "finalized"].includes(current.state) ||
    current.received_bytes !== file.size ||
    current.sha256 !== hash ||
    current.note_id !== noteId
  )
    throw Error("文件仍在接收或摘要不匹配，请稍后核对");
  const result =
    current.state === "finalized"
      ? current
      : await submit(path + "/complete", "POST", {
          ...scope,
          operation_id: slot.completion,
        });
  if (!result.asset_id) throw Error("原件尚未确认");
  return {
    ...(await refreshNotes([noteId])),
    uploadedAssetId: result.asset_id as string,
  };
}

async function cancelPending(slot: UploadAnchor, valid: () => boolean) {
  const {
    library_id,
    authorization_version,
    epoch: library_epoch,
    noteId: note_id,
    uploadId,
  } = slot;
  if (!uploadId || !slot.edit_token) return;
  const scope = { library_id, library_epoch, authorization_version };
  checkScope(await connect(), scope as Origin);
  if (!library_id || !slot.hash || (await checksum(slot.blob)) !== slot.hash)
    throw Error("原文件摘要不匹配");
  const path = "/uploads/" + uploadId;
  const read = () =>
    api(
      path + "?" + new URLSearchParams({ library_id, library_epoch, note_id }),
    );
  let current = await read();
  if (!valid()) throw Error("原占位已变化");
  if (current.state !== "finalized") {
    const result = await submit(path + "/cancel", "POST", {
      ...scope,
      operation_id: uid(),
    });
    if (result.state === "cancelled") return;
    current = await read();
  }
  if (
    current.state !== "finalized" ||
    current.note_id !== note_id ||
    current.sha256 !== slot.hash ||
    current.received_bytes !== slot.size ||
    !current.asset_id
  )
    throw Error("无法核对上传，已保留占用");
  // 已完成的普通附件独立挂在笔记上，取消插入不能解除附件关系。
  if (!slot.mime.startsWith("image/")) return;
  const db = await local;
  const tx = db.transaction(["outbox", "drafts"]);
  const queued = await tx.objectStore("outbox").getAll();
  const drafts = await tx.objectStore("drafts").getAll();
  const link = "asset:" + current.asset_id;
  if (
    !valid() ||
    queued.some(
      (o) =>
        o.library_epoch === library_epoch &&
        o.note_id === note_id &&
        o.body?.markdown?.includes(link),
    ) ||
    drafts.some(
      (d) =>
        d.origin?.library_epoch === library_epoch && d.body?.includes(link),
    )
  )
    throw Error("插入仍在处理或草稿引用原件，已保留占用");
  const result = await submit(path + "/cancel", "POST", {
    ...scope,
    operation_id: uid(),
    note_id,
    asset_id: current.asset_id,
    sha256: slot.hash,
    writer_id: slot.session,
    upload_operation_id: slot.id,
  });
  if (
    result.asset_id !== current.asset_id ||
    result.state !== "finalized" ||
    typeof result.released !== "boolean"
  )
    throw Error("请核对占用解除结果");
}

// The local slot is the serialization point between explicit cancellation,
// another tab retrying the upload, and late completions. Keep uncertain claims.
export async function resolveUploadSlot(
  slot: UploadAnchor,
  cancel: boolean,
  writer: string,
  valid: () => boolean,
  install: () => Promise<boolean>,
) {
  const db = await local,
    key = "upload:" + slot.id;
  const tx = db.transaction("state", "readwrite");
  const current: UploadAnchor | undefined = await tx.store.get(key);
  if (
    !current ||
    current.session !== slot.session ||
    current.epoch !== slot.epoch ||
    current.noteId !== slot.noteId ||
    current.uploadId !== slot.uploadId ||
    current.library_id !== slot.library_id ||
    current.resolution === "inserting" ||
    (!cancel && current.resolution) ||
    !valid()
  )
    throw Error("占位已取消、已变化或插入仍在处理");
  if (cancel && current.edit_token && current.session !== writer)
    throw Error("请由原写入者确认取消");
  current.resolution = cancel ? "cancelling" : "inserting";
  await tx.store.put(current, key);
  await tx.done;
  if (cancel) await cancelPending(current, valid);
  if (!valid()) {
    if (!cancel) {
      delete current.resolution;
      await db.put("state", current, key);
    }
    throw Error("上传位置已变化，未插入原件");
  }
  if (await install()) await db.delete("state", key);
}

type GuardFile = {
  id: string;
  name: string;
  bytes: number;
  sha256: string;
  protected: string[];
};
function guardPrefix(id: string, origin: Origin) {
  return ["ownerHold", origin.library_id, origin.library_epoch, id, ""].join(
    ":",
  );
}
export async function protectAssets(
  id: string,
  session: import("./edit-session").EditSession,
) {
  if (!session.origin || session.noteId !== id) return;
  const db = await local;
  const tx = db.transaction("state", "readwrite");
  const head = await tx.store.get(session.key);
  const origin: Origin = head?.origin || session.origin;
  if (
    origin.library_id !== session.origin.library_id ||
    origin.library_epoch !== session.epoch
  )
    throw Error("知识库已变化，不能登记离线占用");
  const device = (await tx.store.get("device")) || uid();
  await tx.store.put(device, "device");
  const key = guardPrefix(id, origin) + session.writer;
  const attempt = uid();
  await tx.store.put(attempt, key);
  await tx.done;
  checkScope(boot, origin);
  const result = await write(
    "/notes/" + id + "/draft-assets",
    {
      ...identity(origin),
      action: "hold",
      expected_revision: origin.base_revision,
      device_id: device,
      writer_id: session.writer,
      asset_ids: [],
    },
    "PUT",
  );
  if (!result.protected) await forgetGuard(key, attempt);
}
async function forgetGuard(key: string, attempt: string) {
  const tx = (await local).transaction("state", "readwrite");
  if ((await tx.store.get(key)) === attempt) await tx.store.delete(key);
  await tx.done;
}
export async function reviewDeviceAssets(
  note: Note,
  ask: (message: string) => boolean | Promise<boolean>,
) {
  const origin = originalNote(note),
    db = await local;
  await assertSettled(note.id, origin);
  checkScope(await connect(), origin);
  const device = await db.get("state", "device");
  if (!device) throw Error("没有本设备标识，保留所有占用");
  const prefix = guardPrefix(note.id, origin);
  const keys = await db.getAllKeys(
    "state",
    IDBKeyRange.bound(prefix, prefix + "\uffff"),
  );
  const rescanned = new Map<string, string[]>();
  for (const k of keys) {
    const key = String(k),
      attempt = await db.get("state", key);
    if (!attempt) continue;
    const writer = key.slice(prefix.length);
    const path = "/notes/" + note.id + "/draft-assets";
    const body = {
      ...identity(origin),
      expected_revision: origin.base_revision,
      device_id: device,
      writer_id: writer,
      asset_ids: [],
    };
    const preview: { files: GuardFile[]; preview_token: string } = await write(
      path,
      { ...body, action: "preview_release" },
      "PUT",
    );
    if (!preview.files.length) {
      await forgetGuard(key, attempt);
      continue;
    }
    const impact = preview.files
      .map((f) =>
        [
          f.name,
          f.id,
          f.bytes + " 字节",
          f.sha256,
          f.protected.join("、"),
        ].join(" · "),
      )
      .join("\n");
    if (
      !(await ask(
        "解除本设备会话 " +
          writer.slice(-8) +
          " 对以下原件的离线占用？请先确认对应页面和草稿均已同步。解除后会重新检查引用，原件保留。\n" +
          impact,
      ))
    )
      continue;
    await assertSettled(note.id, origin);
    if ((await db.get("state", key)) !== attempt)
      throw Error("占用已更新，请重新核对");
    const result = await write(
      path,
      { ...body, action: "release", preview_token: preview.preview_token },
      "PUT",
    );
    for (const file of result.files) rescanned.set(file.id, file.protected);
    await forgetGuard(key, attempt);
  }
  return [...rescanned].map(
    ([id, reasons]) => id + " · " + (reasons.join("、") || "未发现占用"),
  );
}

export async function searchServer(
  q: string,
  scope: string,
  tag: string,
  favorite: boolean,
  sort: string,
  signal: AbortSignal,
  days = "all",
  createdDays = "all",
  next?: string,
  titleOnly = false,
) {
  const params = new URLSearchParams({
    q,
    limit: "30",
    title_only: String(titleOnly),
    sort: sort === "time" ? "updated_desc" : "relevance",
  });
  if (scope !== "all") {
    const section = boot.sections.find((r: any) => r.code === scope);
    params.set("scope_kind", section ? "section" : "folder");
    params.set(section ? "section_id" : "folder_id", section?.id || scope);
  }
  if (tag) {
    const t = tags.find((t) => t.name === tag);
    if (!t) throw Error("所选标签已变化，请重新选择");
    params.set("tag_ids", t.id);
  }
  if (favorite) params.set("favorite", "true");
  if (days !== "all")
    params.set(
      "updated_since",
      new Date(Date.now() - Number(days) * 86400000).toISOString(),
    );
  if (createdDays !== "all")
    params.set(
      "created_since",
      new Date(Date.now() - Number(createdDays) * 86400000).toISOString(),
    );
  const query = next ? new URLSearchParams(next) : params;
  const page = await api("/search?" + query, { signal });
  const items: Note[] = [];
  appendBundle(
    { notes: page.items, assets: [], versions: [] },
    boot.sections,
    items,
    [],
    [],
  );
  const results = items.map((note, index) => {
    const r = page.items[index];
    return {
      ...note,
      body: "",
      bodyLoaded: false,
      cached: false,
      origin: undefined,
      path: (r.path as string[]).join(" / "),
      reason: r.reason as string,
      highlight: r.highlight as string | undefined,
      attachments: (r.attachments || []) as {
        asset_id: string;
        name: string;
      }[],
      excerpt: (r.snippets || [])
        .flatMap((s: any) => s.segments || [])
        .map((s: any) => s.text || "")
        .join("\n") as string,
    };
  });
  if (page.next_cursor) query.set("cursor", page.next_cursor);
  return {
    items: results,
    next: page.next_cursor ? query.toString() : undefined,
  };
}
export async function selectedProvider() {
  const id = localStorage.getItem("gulunote.provider");
  if (!id) throw Error("请先在当前页面选择服务商；未配置时到设置添加。");
  return id;
}
export async function waitAI(
  id: string,
  signal?: AbortSignal,
  onProgress?: (r: any) => void,
) {
  try {
    const deadline = Date.now() + 300000;
    while (Date.now() < deadline) {
      if (signal?.aborted) throw new DOMException("已取消", "AbortError");
      const r = await api("/ai/requests/" + id, { signal });
      onProgress?.(r);
      if (r.state === "completed") return r;
      if (!["queued", "generating"].includes(r.state))
        throw Error(aiErrorMessage(r.error || r.result_json?.error || r.state));
      await new Promise((r) => setTimeout(r, 700));
    }
    throw Error("等待模型结果超时，可稍后在后台任务查看");
  } catch (e) {
    if (signal?.aborted)
      await write("/ai/requests/" + id + "/cancel").catch(() => {});
    throw e;
  }
}
export async function askServer(
  question: string,
  scope: string | string[],
  signal: AbortSignal,
  onProgress?: (r: any) => void,
  includeArchived = false,
  sessionId?: string,
  options: import("./types").QuestionOptions = {},
) {
  const section = boot.sections.find((r: any) => r.code === scope);
  const selected = Array.isArray(scope)
    ? { kind: "selected_notes", note_ids: [...new Set(scope)].sort() }
    : scope === "all"
      ? { kind: "all" }
      : section
        ? { kind: "section", section_id: section.id }
        : state.notes.some((n) => n.id === scope)
          ? { kind: "selected_notes", note_ids: [scope] }
          : { kind: "folder", folder_id: scope };
  const scopeValue = options.includeGlobal
    ? { kind: "all", include_global: true }
    : options.exactMaterials
      ? {
          ...exactScope(
            Array.isArray(scope) ? scope : [],
            options.taskIds,
            options.projectIds,
          ),
          include_archived: includeArchived,
        }
      : {
          ...selected,
          include_archived: includeArchived,
          ...(options.collectionId
            ? { collection_id: options.collectionId }
            : {}),
          ...(options.includeTasks
            ? { include_tasks: true, task_ids: options.taskIds }
            : {}),
          ...(options.pdfIds?.length
            ? { pdf_asset_ids: options.pdfIds, pdf_pages: options.pdfPages }
            : {}),
        };
  const providerId = options.providerId || (await selectedProvider());
  const provider = (await api("/providers")).items.find(
    (p: any) => p.id === providerId,
  );
  if (!provider) throw Error("所选服务商已删除，请重新选择");
  if (
    options.providerRevision &&
    String(provider.revision) !== options.providerRevision
  )
    throw Error("当前账号配置已变化，请刷新并开始新对话。");
  const key = JSON.stringify([
    boot.library_epoch,
    providerId,
    provider.revision,
    scopeValue,
    options.workflow || "general",
    options.mode || "basic",
  ]);
  // 只有发送时选中的会话才能接收追问。另一页的回执可能在新对话开始后才到。
  const r = await writeRecoverable(
    "/ai/questions",
    {
      question,
      workflow: options.workflow || "general",
      mode: options.mode || "basic",
      scope: scopeValue,
      provider_id: providerId,
      expected_provider_revision: String(provider.revision),
      ...(sessionId ? { session_id: sessionId } : {}),
    },
    key,
    { review: !!options.reviewBeforeSend, signal },
  );
  // 立即绑定回执，否则在首次轮询返回前停止回答，刷新后会丢失当前会话。
  onProgress?.({ id: r.request_id, session_id: r.session_id, state: r.state });
  const result = await waitAI(r.request_id, signal, onProgress);
  return {
    context: result.context_summary,
    requestId: result.id,
    sessionId: result.session_id,
    text: result.result_json.answer,
    mock: result.result_json.mock,
    agentSteps: result.result_json.agent_steps?.length,
    evidence: answerSources(result),
  };
}
export async function exportProject(id:string,withAssets:boolean){
  const result=await write("/exports",{kind:"project_zip",target_ids:[id],include_assets:withAssets});
  return downloadExport(await waitExport(result), "GuLuNote-project.zip");
}
export async function exportFolderServer(id: string) {
  const r = await write("/exports", {
    kind: "folder_zip",
    target_ids: [id],
    include_assets: true,
  });
  return downloadExport(await waitExport(r), "GuLuNote-folder.zip");
}
function downloadExport(url: string, name: string) {
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  document.body.append(link);
  link.click();
  link.remove();
  return url;
}
export async function exportServer(id: string, pdf = false) {
  const r = await write("/exports", {
    kind: pdf ? "note_pdf" : "note_markdown",
    target_ids: [id],
    include_assets: true,
  });
  const url = await waitExport(r);
  return downloadExport(
    url,
    pdf ? "GuLuNote-export.pdf" : "GuLuNote-export.zip",
  );
}
async function waitExport(r: { job_id: string; transfer_id: string }) {
  const deadline = Date.now() + 120000;
  while (Date.now() < deadline) {
    const j = await api("/jobs/" + r.job_id);
    if (j.state === "succeeded") {
      return "/api/v1/transfers/" + r.transfer_id + "/download";
    }
    if (["failed", "cancelled", "needs_confirmation"].includes(j.state))
      throw Error(j.last_error || "导出失败");
    await new Promise((r) => setTimeout(r, 700));
  }
  throw Error("导出仍在后台处理，请在后台任务完成后下载");
}

export const tagOptions = (): {
  id: string;
  name: string;
  revision: string;
}[] => tags;
export async function noteBatch(
  action: "batch" | "batch-preview",
  params: Record<string, unknown>,
) {
  const { library_id, library_epoch, authorization_version } = boot;
  const scope = { library_id, library_epoch, authorization_version };
  checkScope(await connect(), scope as Origin);
  const result = await submit("/notes/" + action, "POST", {
    ...params,
    ...scope,
    operation_id: uid(),
  });
  if (result.transfer_id)
    await downloadExport(await waitExport(result), "GuLuNote-export.zip");
  return result;
}

export const canReviewOriginals = () => !!boot?.capabilities?.management;

export function rootOptions(): { code: Section; id: string }[] {
  return (boot?.sections || []).map((s: any) => ({
    code: s.code,
    id: s.root_folder_id,
  }));
}
export function selectNotes(
  section: Section | undefined,
  folderId: string,
  tag: string,
  archived: boolean,
) {
  const section_id =
    section && boot.sections.find((s: any) => s.code === section)?.id;
  const tag_id = tag ? tags.find((t) => t.name === tag)?.id : undefined;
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
    result.library_id !== origin.library_id ||
    result.library_epoch !== origin.library_epoch ||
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
    ...identity(origin),
    operation_id: uid(),
    expected_revision: origin.base_revision,
    expected_tree_revision: treeRevision,
    event_id: item.event_id,
    field: item.field,
  });
  return refreshNotes([note.id]);
}

function completeBody(body: Note, header: Note, origin: any) {
  return (
    body.id === header.id &&
    body.title === header.title &&
    body.bodyLoaded !== false &&
    typeof body.body === "string" &&
    body.origin?.library_epoch === origin.library_epoch &&
    body.origin?.library_id === origin.library_id &&
    body.origin?.base_revision === String(header.revision) &&
    body.origin.base_content_hash === header.contentHash &&
    body.revision === header.revision &&
    body.contentHash === header.contentHash
  );
}
function checkListing(page: any, origin: any) {
  if (
    page.library_epoch !== origin.library_epoch ||
    page.library_id !== origin.library_id ||
    page.tree_revision !== origin.tree_revision ||
    boot.library_epoch !== origin.library_epoch ||
    boot.library_id !== origin.library_id ||
    boot.tree_revision !== origin.tree_revision
  )
    throw Error("目录或知识库已变化，请刷新后重新选择");
}
async function* referencePages(ids: string[]) {
  const origin = boot;
  for (let i = 0; i < ids.length; i += 50) {
    const page = await api(
      "/notes?include_archived=true&limit=50&note_ids=" +
        ids.slice(i, i + 50).map(encodeURIComponent).join(","),
    );
    checkListing(page, origin);
    yield page.items;
  }
}
export async function noteHeaders(ids: string[]) {
  const headers: Note[] = [];
  for await (const notes of referencePages(ids)) {
    appendBundle(
      { notes, assets: [], versions: [] },
      boot.sections, headers, [], [],
    );
  }
  return headers.map((n) => ({ ...n, body: "", bodyLoaded: false, cached: false }));
}

export async function referenceTitles(ids: string[]) {
  const titles = new Map<string, string | null>(ids.map((id) => [id, null]));
  for await (const page of referencePages(ids))
    for (const row of page) titles.set(row.id, row.title);
  return titles;
}

export async function favoritePage(cursor?: string) {
  const origin = boot;
  const q = new URLSearchParams({ favorite: "true", limit: "30" });
  if (cursor) q.set("cursor", cursor);
  const page = await api("/notes?" + q);
  checkListing(page, origin);
  type Header = { id: string; title: string };
  return {
    items: page.items.map(({ id, title }: Header) => ({ id, title })) as Header[],
    next: page.next_cursor as string | null,
  };
}
export async function openBranch(id: string) {
  if (!state.listingGeneration || state.openedBranches?.includes(id))
    return state;
  const origin = boot,
    generation = state.listingGeneration;
  const catalog = await api(
    "/sync/catalog?partial=true" +
      (id ? "&path_id=" + encodeURIComponent(id) : ""),
  );
  checkListing(catalog, origin);
  if (
    (id && !catalog.opened.includes(id)) ||
    generation !== state.listingGeneration
  )
    throw Error("目录已变化，请刷新");
  if (!id) folderHeads = new Map();
  const folders = new Map((id ? state.folders : []).map((f) => [f.id, f]));
  for (const f of catalog.folders) {
    const r = origin.sections.find((r: any) => r.id === f.section_id);
    folderHeads.set(f.id, f);
    folders.set(f.id, {
      id: f.id,
      name: f.name,
      section: r.code,
      parentId: f.parent_id === r.root_folder_id ? null : f.parent_id,
      revision: String(f.revision),
      treeRevision: catalog.tree_revision,
      libraryEpoch: catalog.library_epoch,
    });
  }
  state = {
    ...state,
    folders: [...folders.values()],
    openedBranches: [
      ...new Set([
        ...(id ? state.openedBranches || [] : []),
        ...catalog.opened,
      ]),
    ],
  };
  return state;
}
export async function readNotePage(
  filter: {
    section?: Section;
    folderId: string;
    tag: string;
    archived: boolean;
    sort: string;
  },
  cursor?: string,
  limit = 30,
) {
  const origin = boot,
    generation = state.listingGeneration;
  const q = new URLSearchParams({
    limit: String(Math.min(limit, 100)),
    sort: filter.sort,
  });
  q.set("count", "true");
  if (filter.section) {
    const section = origin.sections.find((r: any) => r.code === filter.section);
    if (!section) throw Error("分区已变化，请刷新");
    q.set("section_id", section.id);
    if (filter.folderId === "favorites") q.set("favorite", "true");
    else if (filter.folderId !== "root") q.set("folder_id", filter.folderId);
  }
  if (filter.archived) q.set("archived_only", "true");
  if (cursor) q.set("cursor", cursor);
  if (filter.tag) {
    const tag = tags.find((t) => t.name === filter.tag);
    if (!tag) throw Error("标签已变化，请重新选择");
    q.set("tag_id", tag.id);
  }
  const page = await api("/notes?" + q);
  const index: BodyIndex =
    (await (await local).get("state", "body_index:" + origin.library_epoch)) ||
    {};
  checkListing(page, origin);
  if (!generation || generation !== state.listingGeneration)
    throw Error("列表已变化，请刷新");
  const headers: Note[] = [];
  appendBundle(
    {
      notes: page.items.map((n: any) => ({ ...n, markdown: "" })),
      assets: [],
      versions: [],
    },
    origin.sections,
    headers,
    [],
    [],
  );
  const existing = new Map(state.notes.map((n) => [n.id, n]));
  for (const h of headers) {
    const old = existing.get(h.id);
    if (old && BigInt(old.revision) >= BigInt(h.revision)) continue;
    existing.set(h.id, {
      ...h,
      origin: undefined,
      bodyLoaded: false,
      cached: cacheMatches(h, index[h.id]),
    });
  }
  state = { ...state, notes: [...existing.values()] };
  return {
    data: state,
    total: page.total as number,
    ids: headers.map((h) => h.id),
    cursor: page.next_cursor as string | null,
  };
}

export type HomeData = {
  recent: Note[];
  pinned: Note[];
  totals?: { recent: number; pinned: number; inbox: number };
};
// The workbench is a projection. Never replace the open document, cached headers or cursor with it.
export async function readHome(): Promise<HomeData> {
  const origin = boot || (await connect());
  const page = await api("/notes?home=true");
  checkListing(page, origin);
  const totals = page.totals;
  if (
    !totals ||
    ![totals.recent, totals.pinned, totals.inbox].every(
      (n) => Number.isSafeInteger(n) && n >= 0,
    ) ||
    totals.pinned > totals.recent ||
    totals.inbox > totals.recent
  )
    throw Error("工作台总数不完整，请重新读取");
  function list(key: "recent" | "pinned") {
    const rows = page[key];
    if (
      !Array.isArray(rows) ||
      rows.length !== Math.min(totals[key], 6) ||
      new Set(rows.map((r) => r.id)).size !== rows.length
    )
      throw Error("工作台列表不完整，请重新读取");
    const items: Note[] = [];
    appendBundle(
      { notes: rows, assets: [], versions: [] },
      origin.sections,
      items,
      [],
      [],
    );
    return items.map((n, i) => {
      if (!n.section || n.archivedAt || (key === "pinned" && !n.pinned))
        throw Error("笔记状态已变化，请重新读取");
      return {
        ...n,
        body: "",
        bodyLoaded: false,
        origin: undefined,
        cached: false,
        updatedAt:
          key === "recent"
            ? rows[i].content_updated_at || n.updatedAt
            : n.updatedAt,
        contentInferred: key === "recent" && rows[i].content_inferred === true,
        displayPath: [sectionNames[n.section], ...rows[i].folder_path].join(
          " / ",
        ),
      };
    });
  }
  return { recent: list("recent"), pinned: list("pinned"), totals };
}

import { idSet, indexById } from "../lib/group-by";
import { proof } from "./edit-session";
import { local, cacheMatches, type BodyIndex } from "./note-cache";
import { api, boot, connect, recoveryScope } from "./session";
import {
  sectionNames,
  type Asset,
  type Folder,
  type LibraryData,
  type Note,
  type Section,
  type Version,
} from "./types";

type Tag = { id: string; name: string; revision: string };
export type SectionRoot = { id: string; root_folder_id: string; code: Section };
type Directory = { roots: SectionRoot[]; folders: Map<string, any> };

export let state: LibraryData;
export let folderHeads = new Map<string, any>();
let tags: Tag[] = [];
export const tagOptions = () => tags;

// Only publish a fresh directory after its matching cache transaction commits.
export function publish(
  data: LibraryData,
  catalog?: { folders: Map<string, any>; tags: Tag[] },
) {
  if (catalog) {
    folderHeads = catalog.folders;
    tags = catalog.tags;
  }
  state = data;
  return data;
}

export function readFolder(
  f: any,
  roots: SectionRoot[],
  epoch: string,
  revision: string,
): Folder {
  const root = roots.find((r) => r.id === f.section_id)!;
  return {
    id: f.id,
    name: f.name,
    section: root.code,
    parentId: f.parent_id === root.root_folder_id ? null : f.parent_id,
    revision: String(f.revision),
    treeRevision: revision,
    libraryEpoch: epoch,
  };
}

export function readAsset(a: any): Asset {
  return {
    id: a.id,
    noteId: a.owner_note_id,
    name: a.original_name,
    type: a.mime,
    size: a.bytes,
    createdAt: a.created_at,
    url: `/api/v1/assets/${a.id}/download`,
  };
}

export function readNote(
  n: any,
  mode: "body" | "header" | "preview",
  { roots, folders: folderMap }: Directory = {
    roots: boot.sections,
    folders: folderHeads,
  },
  epoch: string = boot.library_epoch,
): Note {
  const f = folderMap.get(n.folder_id);
  const root = roots.find((r) => r.root_folder_id === n.folder_id);
  const section =
    root?.code ||
    roots.find((r) => r.id === (n.section_id || f?.section_id))?.code ||
    state?.folders.find((f) => f.id === n.folder_id)?.section;
  return {
    id: n.id,
    libraryEpoch: epoch,
    origin:
      mode !== "preview" &&
      n.library_epoch === epoch &&
      n.library_id === boot.library_id
        ? proof(n)
        : undefined,
    note_type: n.note_type,
    remark: n.remark,
    next_step: n.next_step,
    tagIds: n.tag_ids,
    treeRevision: n.tree_revision,
    title: n.title,
    body: mode === "body" ? n.markdown : "",
    bodyLoaded: mode === "body",
    cached: mode === "body",
    contentHash: n.content_hash,
    excerpt: n.excerpt,
    archivedAt: n.archived_at,
    // Legacy folder lookups can miss. Home validates the resolved section before publication.
    section: section!,
    folderId: root ? null : n.folder_id,
    tags: n.tags || [],
    pinned: n.is_pinned,
    favorite: n.is_favorite,
    revision: n.revision,
    createdAt: n.created_at,
    updatedAt: n.updated_at,
  };
}

export async function readBodies(
  ids: string[],
  epoch: string,
  directory?: Directory,
) {
  const notes: Note[] = [],
    versions: Version[] = [],
    assets: Asset[] = [];
  for (let offset = 0; offset < ids.length; offset += 50) {
    const batch = await api(
      "/sync/note-bundles?include_versions=false&note_ids=" +
        ids.slice(offset, offset + 50).join(","),
    );
    for (const a of batch.assets) assets.push(readAsset(a));
    for (const v of batch.versions)
      versions.push({
        id: v.id,
        noteId: v.note_id,
        title: v.title,
        body: v.markdown,
        createdAt: v.created_at,
      });
    for (const n of batch.notes)
      notes.push(readNote(n, "body", directory, epoch));
  }
  return { notes, versions, assets };
}

export async function bodyIndex(epoch: string): Promise<BodyIndex> {
  return (await (await local).get("state", "body_index:" + epoch)) || {};
}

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
  const results = (page.items as any[]).map((r) => {
    return {
      ...readNote(r, "preview"),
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

export const canReviewOriginals = () => !!boot?.capabilities?.management;

export function rootOptions(): { code: Section; id: string }[] {
  return (boot?.sections || []).map((s: any) => ({
    code: s.code,
    id: s.root_folder_id,
  }));
}

export function checkListing(page: any, origin: any) {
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
        ids
          .slice(i, i + 50)
          .map(encodeURIComponent)
          .join(","),
    );
    checkListing(page, origin);
    yield page.items;
  }
}
export async function noteHeaders(ids: string[]) {
  const headers: Note[] = [];
  for await (const notes of referencePages(ids))
    for (const n of notes) headers.push(readNote(n, "header"));
  return headers;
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
    items: page.items.map(({ id, title }: Header) => ({
      id,
      title,
    })) as Header[],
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
  const folders = indexById(id ? state.folders : []);
  for (const f of catalog.folders) {
    folderHeads.set(f.id, f);
    folders.set(
      f.id,
      readFolder(
        f,
        origin.sections,
        catalog.library_epoch,
        catalog.tree_revision,
      ),
    );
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
  const index = await bodyIndex(origin.library_epoch);
  checkListing(page, origin);
  if (!generation || generation !== state.listingGeneration)
    throw Error("列表已变化，请刷新");
  const directory = { roots: origin.sections, folders: folderHeads };
  const headers = (page.items as any[]).map((n) =>
    readNote(n, "preview", directory),
  );
  const existing = indexById(state.notes);
  for (const h of headers) {
    const old = existing.get(h.id);
    if (old && BigInt(old.revision) >= BigInt(h.revision)) continue;
    h.cached = cacheMatches(h, index[h.id]);
    existing.set(h.id, h);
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
      idSet(rows).size !== rows.length
    )
      throw Error("工作台列表不完整，请重新读取");
    const directory = { roots: origin.sections, folders: folderHeads };
    return rows.map((row) => {
      const n = readNote(row, "preview", directory);
      if (!n.section || n.archivedAt || (key === "pinned" && !n.pinned))
        throw Error("笔记状态已变化，请重新读取");
      return {
        ...n,
        updatedAt:
          key === "recent"
            ? row.content_updated_at || n.updatedAt
            : n.updatedAt,
        contentInferred: key === "recent" && row.content_inferred === true,
        displayPath: [sectionNames[n.section], ...row.folder_path].join(" / "),
      };
    });
  }
  return { recent: list("recent"), pinned: list("pinned"), totals };
}

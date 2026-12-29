import { indexById } from "../lib/group-by";
import { ask, askText } from "../lib/confirm";
import "../styles/note-workspace.css";
import { moveNoteFocus, toggleSelection } from "./note-list";
import { NoteBatch } from "../components/NoteBatch";
import { DirectoryTransfer } from "../components/DirectoryTransfer";
import { api, recoveryScope, write } from "../data/session";
import { readNotePage, openBranch, tagOptions } from "../data/listing";
import { selectNotes } from "../data/commands";
import {
  pinOfflineFolder,
  unpinOfflineFolder,
  offlinePins,
} from "../data/server";
import { demoMode } from "../data/repository";
import { useState, useEffect, useRef, useMemo, useLayoutEffect } from "react";
import type { WorkspacePosition } from "../data/workspace";
import {
  useNavigate,
  useParams,
  useLocation,
  useOutletContext,
} from "react-router-dom";
import { useLibrary } from "../data/context";
import { type Note, type Section, sectionNames } from "../data/types";
import { folderPath, noteTags } from "../lib/domain";
import { FolderTree } from "../components/FolderTree";
export { FolderSelect } from "../components/FolderPicker";
import {
  ResizeHandle,
  usePanelWidth,
  useAvailableWidth,
} from "../components/ResizeHandle";
import { AnchoredMenu, PageHead, Icon } from "../components/Primitives";
import { NoteList } from "../components/NoteList";
export function Library() {
  const { data, notify, replace, reload } = useLibrary();
  // The transfer carries only an id. Keep the displayed revision inside this view.
  const dragNote = useRef<Note | undefined>(undefined);
  const { section: raw, folderId: folderRaw } = useParams();
  const location = useLocation(),
    navigate = useNavigate();
  const position = useOutletContext<{ position: WorkspacePosition }>()
    ?.position;
  const scope = recoveryScope();
  const saved =
    position?.library?.scope === scope ? position.library : undefined;
  const restoreTop = useRef(saved ? position?.top : undefined);
  const archivedOnly =
    location.pathname === "/library" &&
    new URLSearchParams(location.search).get("archived") === "1";
  const all = location.pathname === "/library" || archivedOnly;
  const [folderMenu, setFolderMenu] = useState<HTMLElement | null>(null);
  const organizing =
    new URLSearchParams(location.search).get("select") === "organize";
  const [selecting, setSelecting] = useState(organizing);
  const [batch, setBatch] = useState(false);
  const [tag, setTag] = useState(saved?.tag ?? "");
  const [compact, setCompact] = useState(saved?.compact ?? false);
  const [revisions, setRevisions] = useState<Record<string, string>>({});
  const section: Section =
    location.pathname === "/inbox"
      ? "inbox"
      : raw && raw in sectionNames
        ? (raw as Section)
        : "work";
  const folderId = folderRaw || "root",
    d = data!;
  const [sort, setSort] = useState(saved?.sort ?? "time"),
    [showTree, setShowTree] = useState(false),
    [limit, setLimit] = useState(saved?.limit ?? 30);
  const availableWidth = useAvailableWidth(".workspace");
  const [width, setWidth] = usePanelWidth(
    "folders",
    210,
    150,
    Math.max(150, Math.min(440, availableWidth - 360)),
  );
  const [transfer, setTransfer] = useState<"import" | "export" | null>(null);
  const [selected, setSelected] = useState<string[]>([]);
  const [selectionId, setSelectionId] = useState<string>();
  const request = useRef(0);
  const multiButton = useRef<HTMLButtonElement>(null);
  const [matching, setMatching] = useState(false);
  function clearSelection() {
    request.current++;
    setMatching(false);
    setSelected([]);
    setSelectionId(undefined);
    setAnchor(undefined);
    setRevisions({});
  }
  async function selectMatching() {
    const version = ++request.current;
    setMatching(true);
    try {
      const result = demoMode
        ? {
            batch_id: undefined,
            revisions: Object.fromEntries(
              rows.map((n) => [n.id, String(n.revision)]),
            ),
          }
        : await selectNotes(
            all ? undefined : section,
            folderId,
            tag,
            archivedOnly,
          );
      if (request.current !== version) return;
      setSelectionId(result.batch_id);
      setAnchor(undefined);
      setSelected(Object.keys(result.revisions));
      setRevisions(result.revisions);
    } catch (e) {
      if (request.current === version) notify((e as Error).message);
    } finally {
      if (request.current === version) setMatching(false);
    }
  }
  const [anchor, setAnchor] = useState<string>();
  const [cacheBusy, setCacheBusy] = useState(false),
    [pinnedOffline, setPinnedOffline] = useState(false);
  const current = d.folders.find((f) => f.id === folderId);
  useEffect(() => {
    void offlinePins().then((p) =>
      setPinnedOffline(
        p.some(
          (p) => p.section === section && p.folderId === (current?.id || null),
        ),
      ),
    );
  }, [section, current?.id]);
  const [page, setPage] = useState<{
    ids: string[];
    cursor: string | null;
    total?: number;
  }>({
    ids: [],
    cursor: null,
  });
  const [reading, setReading] = useState(false),
    [pageError, setPageError] = useState("");
  const pageRequest = useRef(0);
  const readPage = async (more = false) => {
    const ticket = ++pageRequest.current;
    setReading(true);
    setPageError("");
    if (!more) setPage({ ids: [], cursor: null });
    try {
      if (
        !all &&
        !["root", "favorites"].includes(folderId) &&
        !d.openedBranches?.includes(folderId)
      ) {
        const branch = await openBranch(folderId);
        if (ticket !== pageRequest.current) return;
        replace(branch);
      }
      const filter = {
        section: all ? undefined : section,
        folderId,
        tag,
        archived: archivedOnly,
        sort,
      };
      // Re-read fresh rows on Back. Only the previous depth and controls survive.
      const ids = more ? [...page.ids] : [];
      let result = await readNotePage(
        filter,
        more ? page.cursor || undefined : undefined,
        more ? 30 : limit,
      );
      if (ticket !== pageRequest.current) return;
      ids.push(...result.ids);
      while (!more && result.cursor && ids.length < limit) {
        result = await readNotePage(filter, result.cursor, limit - ids.length);
        if (ticket !== pageRequest.current) return;
        ids.push(...result.ids);
      }
      replace(result.data);
      setPage({ ids, cursor: result.cursor, total: result.total });
      if (more) setLimit(limit + 30);
    } catch (e) {
      if (ticket === pageRequest.current) setPageError((e as Error).message);
    } finally {
      if (ticket === pageRequest.current) setReading(false);
    }
  };
  useEffect(() => {
    if (d.listingGeneration) void readPage();
    return () => {
      pageRequest.current++;
    };
  }, [folderId, section, all, archivedOnly, tag, sort, d.listingGeneration]);
  const byId = useMemo(
    () => (d.listingGeneration ? indexById(d.notes) : null),
    [d.listingGeneration, d.notes],
  );
  const rows = byId
    ? page.ids.flatMap((id) => byId.get(id) ?? [])
    : d.notes
        .filter(
          (n) =>
            !!n.archivedAt === archivedOnly && (!tag || n.tags.includes(tag)),
        )
        .filter(
          (n) =>
            all ||
            (n.section === section &&
              (folderId === "favorites"
                ? n.favorite
                : folderId === "root" || n.folderId === folderId)),
        )
        .sort(
          (a, b) =>
            Number(b.pinned) - Number(a.pinned) ||
            (sort === "time"
              ? b.updatedAt.localeCompare(a.updatedAt)
              : sort === "created"
                ? b.createdAt.localeCompare(a.createdAt)
                : a.title.localeCompare(b.title, "zh")),
        );
  useLayoutEffect(() => {
    if (position) position.library = { scope, tag, sort, compact, limit };
  }, [position, scope, tag, sort, compact, limit]);
  useLayoutEffect(() => {
    if (restoreTop.current == null || (d.listingGeneration && !page.ids.length))
      return;
    const node = document.querySelector<HTMLElement>(".workspace");
    if (node) node.scrollTop = restoreTop.current;
    restoreTop.current = undefined;
  }, [d.listingGeneration, page.ids]);
  useEffect(() => {
    setShowTree(false);
    setSelecting(organizing);
    clearSelection();
    return () => {
      request.current++;
    };
  }, [folderId, section, all, archivedOnly, tag, organizing]);
  const children =
    all || folderId === "favorites"
      ? []
      : d.folders.filter(
          (f) => f.section === section && f.parentId === (current?.id || null),
        );
  async function changeTag(action: string) {
    const source = tagOptions().find((t) => t.name === tag);
    if (!source) throw Error("标签已变化，请刷新");
    const title =
      action === "merge"
        ? "合并标签"
        : action === "delete"
          ? "删除标签"
          : "重命名标签";
    const target =
      action === "delete"
        ? ""
        : await askText({
            title,
            message: "当前标签为「" + source.name + "」。",
            input: {
              label: action === "merge" ? "要合入的已有标签" : "新名称",
              maxLength: 128,
            },
            confirm: "查看影响",
          });
    if (target === null) return;
    const path = "/tags/" + source.id + "/changes";
    const body = { action, target, expected_revision: source.revision };
    const preview = await write(path, body);
    if (
      !(await ask({
        title,
        message:
          "「" +
          source.name +
          "」" +
          (target ? " → 「" + target + "」" : " 将被删除"),
        detail: ["将影响 " + preview.notes + " 篇笔记，原标签筛选须重新选择。"],
        confirm: title,
        danger: action !== "rename",
      }))
    )
      return;
    await write(path, { ...body, confirmation: preview.confirmation });
    await reload();
  }
  const visible = rows.slice(0, limit);
  const more = !!page.cursor || rows.length > limit;
  function selectPage() {
    clearSelection();
    setSelected(visible.map((n) => n.id));
    setRevisions(
      Object.fromEntries(visible.map((n) => [n.id, String(n.revision)])),
    );
  }
  function toggleNote(id: string, range: boolean) {
    request.current++;
    setMatching(false);
    const next = toggleSelection(
      visible,
      { ids: selected, anchor, selectionId, revisions },
      id,
      range,
    );
    if (!next) {
      notify("匹配范围已变化，请重新全选");
      return;
    }
    if (!next.ids.length) clearSelection();
    else {
      setSelected(next.ids);
      setRevisions(next.revisions);
      setAnchor(next.anchor);
    }
  }
  return (
    <section
      className="content-panel library-page"
      onKeyDown={(e) => {
        if (
          e.defaultPrevented ||
          e.nativeEvent.isComposing ||
          batch ||
          document.querySelector("dialog[open],[role=menu]")
        )
          return;
        const target = e.target as HTMLElement;
        if (
          target.closest(
            "input:not([type=checkbox]),select,textarea,[contenteditable=true]",
          )
        )
          return;
        if (selecting && e.key === "Escape") {
          e.preventDefault();
          clearSelection();
          setSelecting(false);
          multiButton.current?.focus();
        } else if (
          selecting &&
          (e.ctrlKey || e.metaKey) &&
          e.key.toLowerCase() === "a" &&
          target.closest(".library-content")
        ) {
          e.preventDefault();
          selectPage();
        }
      }}
    >
      {batch && (
        <NoteBatch
          selectionId={selectionId}
          selection={Object.fromEntries(
            selected.map((id) => [id, revisions[id]]),
          )}
          onClose={() => setBatch(false)}
          onComplete={(ids) => {
            const remaining = selected.filter((id) => !ids.includes(id));
            if (remaining.length) setSelected(remaining);
            else {
              clearSelection();
              setSelecting(false);
            }
          }}
        />
      )}
      <PageHead
        kicker=""
        title={
          archivedOnly
            ? "已归档"
            : all
              ? "全部笔记"
              : current?.name || sectionNames[section]
        }
        description={
          reading
            ? "正在读取…"
            : d.listingGeneration
              ? page.total === undefined
                ? "总数待核对"
                : `${page.total} 篇笔记`
              : `${demoMode ? "" : "本机缓存 "}${rows.length} 篇笔记`
        }
        action={
          !all &&
          folderId !== "favorites" && (
            <div className="action-row">
              <button
                className="secondary"
                aria-haspopup="menu"
                aria-expanded={!!folderMenu}
                onClick={(e) =>
                  setFolderMenu(folderMenu ? null : e.currentTarget)
                }
              >
                目录操作 <Icon name="more" />
              </button>
              {folderMenu && (
                <AnchoredMenu
                  label="目录操作"
                  anchor={folderMenu}
                  onClose={() => setFolderMenu(null)}
                >
                  <button role="menuitem" onClick={() => setTransfer("import")}>
                    导入笔记
                  </button>
                  <button role="menuitem" onClick={() => setTransfer("export")}>
                    导出目录
                  </button>
                  {section !== "inbox" && (
                    <button
                      role="menuitem"
                      onClick={() =>
                        void api("/sections")
                          .then((r) => {
                            const root = r.items.find(
                              (s: any) => s.code === section,
                            )?.root_folder_id;
                            navigate(
                              "/knowledge?project=" + (current?.id || root),
                            );
                          })
                          .catch((e) => notify(e.message))
                      }
                    >
                      接续这个目录
                    </button>
                  )}
                  <button
                    role="menuitem"
                    disabled={cacheBusy}
                    onClick={() => {
                      setCacheBusy(true);
                      void (
                        pinnedOffline
                          ? unpinOfflineFolder(
                              section,
                              current?.id || null,
                            ).then(() => setPinnedOffline(false))
                          : pinOfflineFolder(section, current?.id || null).then(
                              (d) => {
                                replace(d);
                                setPinnedOffline(true);
                                notify(
                                  "该目录已固定离线缓存，之后的内容变化会在联网时更新缓存",
                                );
                              },
                            )
                      )
                        .catch((e) => notify(e.message))
                        .finally(() => setCacheBusy(false));
                    }}
                  >
                    {cacheBusy
                      ? "正在缓存正文…"
                      : pinnedOffline
                        ? "取消离线固定"
                        : "固定离线缓存"}
                  </button>
                </AnchoredMenu>
              )}
            </div>
          )
        }
      />
      {transfer && (
        <DirectoryTransfer
          key={`${section}:${folderId}:${transfer}`}
          section={section}
          folderId={current?.id || null}
          mode={transfer}
          onClose={() => setTransfer(null)}
        />
      )}
      {archivedOnly && <p>取消归档将保留笔记当前位置、正文与引用。</p>}
      {!all && (
        <button
          className="secondary mobile-folder-toggle"
          aria-expanded={showTree}
          onClick={() => setShowTree(!showTree)}
        >
          {showTree ? "收起目录" : "选择目录"}
        </button>
      )}
      <div
        className={all ? "" : "folder-layout"}
        style={
          all
            ? undefined
            : { gridTemplateColumns: `${width}px 6px minmax(0,1fr)` }
        }
      >
        {!all && (
          <>
            <aside className={`folder-tree ${showTree ? "expanded" : ""}`}>
              <FolderTree
                dragNote={dragNote}
                key={section}
                section={section}
                currentId={folderId}
              />
            </aside>
            <ResizeHandle
              label="调整目录宽度"
              value={width}
              onChange={setWidth}
              min={150}
              max={440}
              reset={210}
            />
          </>
        )}
        <div className="library-content">
          <div
            className={
              selecting ? "list-toolbar selecting-notes" : "list-toolbar"
            }
          >
            <button
              ref={multiButton}
              className={selecting ? "text-button" : "secondary"}
              disabled={!selecting && !rows.length}
              aria-pressed={selecting}
              onClick={() => {
                if (selecting) clearSelection();
                setSelecting(!selecting);
              }}
            >
              {selecting ? "退出多选" : "多选"}
            </button>
            {selecting ? (
              <>
                <span role="status">已选 {selected.length} 篇</span>
                {more && (
                  <button className="text-button" onClick={selectPage}>
                    选择当前页
                  </button>
                )}
                <button
                  className="text-button"
                  disabled={matching}
                  title="选择全部匹配"
                  onClick={() => void selectMatching()}
                >
                  {matching ? "选择中…" : more ? "选择全部匹配" : "全选"}
                </button>
                <button
                  className="text-button"
                  disabled={!selected.length && !matching}
                  onClick={() => {
                    clearSelection();
                    multiButton.current?.focus();
                  }}
                >
                  取消选择
                </button>
                <div className="note-batch-actions">
                  {!archivedOnly && (
                    <button
                      className="secondary"
                      disabled={
                        matching || !selected.length || selected.length > 8
                      }
                      title="选择 1–8 篇笔记提问"
                      onClick={() =>
                        navigate(
                          "/assistant?notes=" +
                            selected.map(encodeURIComponent).join(","),
                        )
                      }
                    >
                      <Icon name="spark" /> AI 问答
                    </button>
                  )}
                  <button
                    className={organizing ? "primary" : "secondary"}
                    disabled={matching || !selected.length}
                    onClick={() =>
                      navigate("/organize", {
                        state: { organize: { ids: selected, scope } },
                      })
                    }
                  >
                    整理选中笔记
                  </button>
                  <button
                    className={organizing ? "secondary" : "primary"}
                    disabled={matching || !selected.length}
                    onClick={() => setBatch(true)}
                  >
                    批量管理
                  </button>
                </div>
              </>
            ) : (
              <>
                <select
                  className="secondary"
                  value={tag}
                  aria-label="标签筛选"
                  onChange={(e) => {
                    setTag(e.target.value);
                    setLimit(30);
                  }}
                >
                  <option value="">所有标签</option>
                  {(d.listingGeneration
                    ? tagOptions().map((t) => t.name)
                    : noteTags(d.notes)
                  ).map((t) => (
                    <option key={t}>{t}</option>
                  ))}
                </select>
                {tag && (
                  <>
                    {[
                      ["rename", "改名"],
                      ["merge", "合并"],
                      ["delete", "删除标签"],
                    ].map(([action, label]) => (
                      <button
                        key={action}
                        onClick={() =>
                          void changeTag(action).catch((e) => notify(e.message))
                        }
                      >
                        {label}
                      </button>
                    ))}
                    {!tagOptions().some((t) => t.name === tag) && (
                      <span role="alert">标签已失效，请重新选择筛选条件</span>
                    )}
                  </>
                )}
                <button
                  className="secondary"
                  aria-pressed={compact}
                  onClick={() => setCompact(!compact)}
                >
                  {compact ? "摘要" : "紧凑"}
                </button>
                {!all && current && (
                  <span className="folder-crumb">
                    {folderPath(d.folders, current.id, section)}
                  </span>
                )}
                <select
                  className="secondary"
                  aria-label="笔记排序"
                  value={sort}
                  onChange={(e) => {
                    setSort(e.target.value);
                    setLimit(30);
                  }}
                >
                  <option value="time">最近修改</option>
                  <option value="created">最近创建</option>
                  <option value="title">标题 A–Z</option>
                </select>
              </>
            )}
          </div>
          {pageError && (
            <p role="alert">
              {pageError}
              <button onClick={() => void readPage()}>重新读取</button>
            </p>
          )}
          {!reading && !pageError && !rows.length && (
            <div className="child-folders">
              {children.map((f) => (
                <button
                  className="secondary"
                  key={f.id}
                  onClick={() =>
                    navigate(`/sections/${section}/folders/${f.id}`)
                  }
                >
                  <Icon name="folder" />
                  {f.name}
                </button>
              ))}
            </div>
          )}
          <div
            className="note-list"
            onKeyDown={(e) => {
              const target = e.target as HTMLElement;
              if (
                selecting &&
                e.key === "Enter" &&
                target.matches(".note-select")
              ) {
                e.preventDefault();
                target.click();
              } else
                moveNoteFocus(
                  e,
                  target.matches(".note-select") ? ".note-select" : ".note-row",
                );
            }}
            onDragStartCapture={
              selecting ? (e) => e.preventDefault() : undefined
            }
            onContextMenuCapture={
              selecting ? (e) => e.stopPropagation() : undefined
            }
            onClick={(e) => {
              const target = e.target as HTMLElement;
              if (selecting && target.matches(".note-row-wrap")) {
                const id =
                  target.querySelector<HTMLElement>(".note-row")?.dataset
                    .noteId;
                if (id) toggleNote(id, e.shiftKey);
              }
            }}
          >
            <NoteList
              dragNote={dragNote}
              compact={compact}
              selected={selected}
              onSelect={selecting ? toggleNote : undefined}
              notes={visible}
              showActions={!selecting}
              empty={
                reading
                  ? "正在读取列表…"
                  : pageError
                    ? "列表尚未读取"
                    : children.length
                      ? "本层没有笔记，可打开上方的子文件夹。"
                      : "还没有笔记。可直接新建或从设置中导入。"
              }
            />
          </div>
          {!!d.listingGeneration && page.cursor && (
            <button
              disabled={reading}
              className="text-button"
              onClick={() => void readPage(true)}
            >
              加载更多
            </button>
          )}
          {!page.cursor && rows.length > limit && (
            <button
              className="text-button"
              onClick={() => setLimit(limit + 30)}
            >
              加载更多
            </button>
          )}
        </div>
      </div>
    </section>
  );
}

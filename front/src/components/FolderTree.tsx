import { workspace, remember } from "../data/workspace";
import { openBranch } from "../data/server";
import { DirectoryTransfer } from "./DirectoryTransfer";
import { NoteMenu } from "./NoteMenu";
import { NoteActions } from "./NoteActions";
import { useEffect, useRef, useState, type DragEvent } from "react";
import { useNavigate } from "react-router-dom";
import { useLibrary } from "../data/context";
import { resolveCreated } from "../data/repository";
import {
  type Folder,
  type Note,
  type Section,
  sectionNames,
  uid,
} from "../data/types";
import { descendants, folderPath } from "../lib/domain";
import { AnchoredMenu, ErrorMessage, Icon, Modal } from "./Primitives";
import { FolderSelect } from "./FolderPicker";

export function FolderTree({
  section,
  currentId,
  currentNoteId,
  onOpen,
}: {
  section: Section;
  currentId: string;
  currentNoteId?: string;
  onOpen?: (id: string) => void;
}) {
  const { data, run, replace } = useLibrary();
  const navigate = useNavigate();
  const [closed, setClosed] = useState<string[]>(() => {
    try {
      const saved = JSON.parse(
        localStorage.getItem(`gulunote.folders.${section}`) || "[]",
      );
      return Array.isArray(saved)
        ? saved.filter((id) => typeof id === "string")
        : [];
    } catch {
      return [];
    }
  });
  const [transfer, setTransfer] = useState<{
    id: string;
    mode: "import" | "export";
  } | null>(null);
  const [edit, setEdit] = useState<Folder | null>(null),
    [isNew, setNew] = useState(false),
    [menu, setMenu] = useState<string | null>(null);
  const [moving, setMoving] = useState<Folder | null>(null),
    [target, setTarget] = useState<{ s: Section; f: string | null }>({
      s: section,
      f: null,
    });
  const [deleting, setDeleting] = useState<Folder | null>(null),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  const [peek, showHidden] = useState(false);
  const hidden = new Set(workspace().hiddenTree?.[section] || []);
  function hide(id?: string) {
    const next = new Set(hidden);
    if (!id) next.clear();
    else if (next.has(id)) next.delete(id);
    else next.add(id);
    try {
      remember({
        hiddenTree: { ...workspace().hiddenTree, [section]: [...next] },
      });
      if (!next.size) showHidden(false);
    } catch {
      setError("无法保存本机目录偏好");
    }
  }
  const treeRef = useRef<HTMLDivElement>(null);
  const menuAnchor = useRef<HTMLElement | null>(null);
  const [noteMenu, setNoteMenu] = useState<{
    note: Note;
    anchor: HTMLElement;
  } | null>(null);
  const [detailNote, setDetailNote] = useState<Note | null>(null);
  const [renaming, setRenaming] = useState<Note | null>(null);
  const [noteName, setNoteName] = useState("");
  const rename = (note: Note) => {
    setRenaming(note);
    setNoteName(note.title);
  };
  const createNote = async (parentId: string | null) => {
    const id = uid(),
      at = new Date().toISOString();
    setMenu(null);
    setError("");
    try {
      await run({
        type: "note.create",
        note: {
          id,
          title: "未命名笔记",
          body: "",
          section,
          folderId: parentId,
          tags: [],
          pinned: false,
          favorite: false,
          revision: 1,
          createdAt: at,
          updatedAt: at,
        },
      });
      navigate(`/notes/${resolveCreated(id)}`);
    } catch (e) {
      setError((e as Error).message);
    }
  };
  const [query, setQuery] = useState("");
  const [dropTarget, setDropTarget] = useState<string | null>(null);
  const currentNote = currentNoteId
    ? data!.notes.find((n) => n.id === currentNoteId)
    : undefined;
  const selectedFolderId = currentNote?.folderId || currentId;
  const expand = (id: string) => {
    setClosed((old) => old.filter((x) => x !== id));
    if (data!.listingGeneration && !data!.openedBranches?.includes(id))
      void openBranch(id)
        .then(replace)
        .catch((e) => setError(e.message));
  };
  useEffect(() => {
    if (
      selectedFolderId &&
      !["root", "favorites"].includes(selectedFolderId) &&
      data!.listingGeneration
    )
      expand(selectedFolderId);
  }, [selectedFolderId, data!.listingGeneration]);
  const reveal = () => {
    const ancestors = new Set<string>();
    let folder = data!.folders.find((f) => f.id === selectedFolderId);
    while (folder && !ancestors.has(folder.id)) {
      ancestors.add(folder.id);
      folder = data!.folders.find((f) => f.id === folder!.parentId);
    }
    setClosed((old) => old.filter((id) => !ancestors.has(id)));
  };
  useEffect(() => {
    const ancestors = new Set<string>();
    let folder = data!.folders.find((f) => f.id === selectedFolderId);
    if (currentNoteId && folder) ancestors.add(folder.id);
    while (folder?.parentId && !ancestors.has(folder.parentId)) {
      ancestors.add(folder.parentId);
      folder = data!.folders.find((f) => f.id === folder!.parentId);
    }
    setClosed((old) => old.filter((id) => !ancestors.has(id)));
  }, [selectedFolderId, currentNoteId, section, data!.openedBranches]);
  const open = (id: string) =>
    onOpen
      ? onOpen(id)
      : navigate(
          section === "inbox" && id === "root"
            ? "/inbox"
            : `/sections/${section}/folders/${id}`,
        );
  useEffect(() => {
    try {
      localStorage.setItem(
        `gulunote.folders.${section}`,
        JSON.stringify(closed),
      );
    } catch {
      /* 本次有效。 */
    }
  }, [closed, section]);
  const begin = (parentId: string | null) => {
    setQuery("");
    setEdit({ id: uid(), name: "", section, parentId });
    setNew(true);
    setMenu(null);
    setError("");
    if (parentId) setClosed((old) => old.filter((id) => id !== parentId));
  };
  const search = query.trim().toLocaleLowerCase();
  const matchingFolders = new Set<string>();
  if (search) {
    const matches = [
      ...data!.folders
        .filter(
          (f) =>
            f.section === section &&
            folderPath(data!.folders, f.id, section)
              .toLocaleLowerCase()
              .includes(search),
        )
        .map((f) => f.id),
      ...data!.notes
        .filter(
          (n) =>
            !n.archivedAt &&
            n.section === section &&
            `${folderPath(data!.folders, n.folderId, section)} / ${n.title}`
              .toLocaleLowerCase()
              .includes(search),
        )
        .map((n) => n.folderId),
    ];
    for (const id of matches) {
      let folder = data!.folders.find((f) => f.id === id);
      while (folder && !matchingFolders.has(folder.id)) {
        matchingFolders.add(folder.id);
        folder = data!.folders.find((f) => f.id === folder!.parentId);
      }
    }
  }
  const dragNote = useRef<Note | undefined>(undefined);
  const dragStart = (event: DragEvent, kind: "folder" | "note", id: string) => {
    dragNote.current =
      kind === "note" ? data!.notes.find((n) => n.id === id) : undefined;
    event.dataTransfer.setData(
      "application/x-gulunote-tree",
      JSON.stringify({ kind, id }),
    );
    event.dataTransfer.effectAllowed = "move";
    setMenu(null);
  };
  const dragOver = (event: DragEvent, id: string | null) => {
    if (
      busy ||
      !event.dataTransfer.types.includes("application/x-gulunote-tree")
    )
      return;
    event.preventDefault();
    event.stopPropagation();
    event.dataTransfer.dropEffect = "move";
    setDropTarget(id || "root");
  };
  const drop = async (event: DragEvent, parentId: string | null) => {
    event.preventDefault();
    event.stopPropagation();
    setDropTarget(null);
    if (busy) return;
    setError("");
    try {
      const item = JSON.parse(
        event.dataTransfer.getData("application/x-gulunote-tree"),
      );
      setBusy(true);
      if (item.kind === "folder") {
        const folder = data!.folders.find((f) => f.id === item.id);
        if (!folder) throw Error("文件夹不存在，请刷新后重试");
        if (parentId && descendants(data!.folders, folder.id).has(parentId))
          throw Error("不能将文件夹移入自身或它的子文件夹");
        if (folder.section !== section || folder.parentId !== parentId)
          await run({
            type: "folder.save",
            folder: { ...folder, section, parentId },
          });
      } else if (item.kind === "note") {
        const note =
          dragNote.current?.id === item.id ? dragNote.current : undefined;
        if (!note) throw Error("笔记不存在，请刷新后重试");
        if (note.section !== section || note.folderId !== parentId)
          await run({
            type: "note.meta",
            original: note,
            id: note.id,
            patch: { section, folderId: parentId },
          });
      }
      if (parentId) setClosed((old) => old.filter((id) => id !== parentId));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const save = async () => {
    if (!edit || busy) return;
    setBusy(true);
    setError("");
    try {
      await run({
        type: "folder.save",
        folder: { ...edit, name: edit.name.trim() },
      });
      setClosed(closed.filter((id) => id !== edit.parentId));
      open(resolveCreated(edit.id));
      setEdit(null);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const input = (
    <form
      className="inline-create"
      onSubmit={(e) => {
        e.preventDefault();
        void save();
      }}
    >
      <input
        autoFocus
        className="form-input"
        aria-label={isNew ? "新文件夹名称" : "重命名文件夹"}
        placeholder="文件夹名称"
        value={edit?.name || ""}
        required
        onChange={(e) => setEdit(edit && { ...edit, name: e.target.value })}
        onKeyDown={(e) => {
          if (e.key === "Escape") {
            e.preventDefault();
            setEdit(null);
            setError("");
          }
        }}
      />
      <button
        className="text-button"
        type="button"
        disabled={busy}
        onClick={() => {
          setEdit(null);
          setError("");
        }}
      >
        取消
      </button>
    </form>
  );
  const moveTreeFocus = (current: HTMLElement, delta: number) => {
    const rows = Array.from(
      treeRef.current?.querySelectorAll<HTMLElement>(
        ".tree-items .tree-row:not(:disabled)",
      ) || [],
    );
    const index = rows.indexOf(current);
    if (index < 0 || !rows.length) return;
    rows[(index + delta + rows.length) % rows.length]?.focus();
  };
  const noteNodes = (parent: string | null, depth: number) =>
    data!.notes
      .filter(
        (n) =>
          n.section === section &&
          !n.archivedAt &&
          (peek || search || !hidden.has(n.id)) &&
          n.folderId === parent &&
          (!search ||
            `${folderPath(data!.folders, n.folderId, section)} / ${n.title}`
              .toLocaleLowerCase()
              .includes(search)),
      )
      .sort((a, b) => a.title.localeCompare(b.title, "zh"))
      .map((n) =>
        renaming?.id === n.id ? (
          <form
            className="inline-create"
            key={n.id}
            onSubmit={async (e) => {
              e.preventDefault();
              setError("");
              try {
                await run({
                  type: "note.rename",
                  original: renaming,
                  id: n.id,
                  title: noteName,
                });
                setRenaming(null);
                requestAnimationFrame(() =>
                  treeRef.current
                    ?.querySelector<HTMLButtonElement>(
                      `[data-note-id="${n.id}"]`,
                    )
                    ?.focus(),
                );
              } catch (e) {
                setError((e as Error).message);
              }
            }}
          >
            <input
              className="form-input"
              autoFocus
              aria-label="重命名笔记"
              value={noteName}
              required
              maxLength={512}
              onChange={(e) => setNoteName(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Escape") {
                  e.preventDefault();
                  setRenaming(null);
                  requestAnimationFrame(() =>
                    treeRef.current
                      ?.querySelector<HTMLButtonElement>(
                        `[data-note-id="${n.id}"]`,
                      )
                      ?.focus(),
                  );
                }
              }}
            />
          </form>
        ) : (
          <button
            key={n.id}
            className={`tree-row tree-note-row ${currentNoteId === n.id ? "active" : ""}`}
            data-note-id={n.id}
            data-tree-hidden={hidden.has(n.id) || undefined}
            style={{ paddingLeft: 26 + depth * 10 }}
            draggable={!busy}
            onDragStart={(e) => dragStart(e, "note", n.id)}
            onDragEnd={() => setDropTarget(null)}
            role="treeitem"
            aria-level={depth + 1}
            aria-selected={currentNoteId === n.id}
            title={`${folderPath(data!.folders, n.folderId, section)} / ${n.title}`}
            onClick={() => navigate(`/notes/${n.id}`)}
            onContextMenu={(e) => {
              e.preventDefault();
              setNoteMenu({ note: n, anchor: e.currentTarget });
            }}
            onKeyDown={(e) => {
              if (e.key === "F2") {
                e.preventDefault();
                rename(n);
              } else if (e.key === "ArrowDown") {
                e.preventDefault();
                moveTreeFocus(e.currentTarget, 1);
              } else if (e.key === "ArrowUp") {
                e.preventDefault();
                moveTreeFocus(e.currentTarget, -1);
              } else if (e.key === "ArrowLeft" && n.folderId) {
                e.preventDefault();
                treeRef.current
                  ?.querySelector<HTMLButtonElement>(
                    `[data-folder-id="${n.folderId}"]`,
                  )
                  ?.focus();
              }
            }}
          >
            <Icon name="book" />
            <span className="tree-label">{n.title}</span>
          </button>
        ),
      );
  const sectionFolders = data!.folders.filter((f) => f.section === section);
  const populated = new Set<string>();
  for (const folder of sectionFolders)
    if (folder.parentId) populated.add(folder.parentId);
  for (const note of data!.notes)
    if (note.section === section && note.folderId) populated.add(note.folderId);
  const foldable = [...populated].filter(
    (id) => !data!.listingGeneration || data!.openedBranches?.includes(id),
  );
  const fold = !!search || foldable.some((id) => !closed.includes(id));
  const tree = (parent: string | null, depth = 0): React.ReactNode =>
    sectionFolders
      .filter(
        (f) =>
          f.parentId === parent &&
          (peek || search || !hidden.has(f.id)) &&
          (!search || matchingFolders.has(f.id)),
      )
      .sort((a, b) => a.name.localeCompare(b.name, "zh"))
      .map((f) => {
        const unread =
          data!.listingGeneration && !data!.openedBranches?.includes(f.id);
        const hasChildren = !!unread || populated.has(f.id);
        const expanded =
          hasChildren && !unread && (!!search || !closed.includes(f.id));
        const toggleName = !hasChildren
          ? "空文件夹"
          : search && expanded
            ? "正在显示搜索结果"
            : expanded
              ? "折叠"
              : "展开";
        return (
          <div key={f.id} className="folder-tree-node">
            <div
              className={`folder-tree-line ${dropTarget === f.id ? "drop-target" : ""}`}
              style={{ paddingLeft: Math.min(depth, 8) * 10 }}
              onDragOver={(e) => dragOver(e, f.id)}
              onDragLeave={() => setDropTarget(null)}
              onDrop={(e) => void drop(e, f.id)}
              onContextMenu={(e) => {
                e.preventDefault();
                menuAnchor.current = e.currentTarget;
                setMenu(f.id);
              }}
            >
              <button
                className="tree-toggle"
                aria-label={toggleName + f.name}
                title={toggleName + " · " + f.name}
                aria-expanded={hasChildren ? expanded : undefined}
                disabled={!hasChildren || (!!search && expanded)}
                type="button"
                onClick={() =>
                  expanded ? setClosed([...closed, f.id]) : expand(f.id)
                }
              >
                <Icon name={expanded ? "folder-open" : "folder"} />
              </button>
              {edit?.id === f.id && !isNew ? (
                input
              ) : (
                <button
                  className={`tree-row ${!currentNoteId && selectedFolderId === f.id ? "active" : ""}`}
                  role="treeitem"
                  data-folder-id={f.id}
                  data-tree-hidden={hidden.has(f.id) || undefined}
                  aria-level={depth + 1}
                  aria-expanded={hasChildren ? expanded : undefined}
                  aria-selected={!currentNoteId && selectedFolderId === f.id}
                  draggable={!busy}
                  onDragStart={(e) => dragStart(e, "folder", f.id)}
                  onDragEnd={() => setDropTarget(null)}
                  title={folderPath(data!.folders, f.id, section)}
                  type="button"
                  onClick={() => {
                    if (hasChildren && !expanded && !unread) expand(f.id);
                    open(f.id);
                  }}
                  onKeyDown={(e) => {
                    if (e.key === "F2") {
                      e.preventDefault();
                      setEdit({ ...f });
                      setNew(false);
                      setMenu(null);
                      setError("");
                    } else if (e.key === "ArrowRight" && hasChildren) {
                      e.preventDefault();
                      if (!expanded) expand(f.id);
                      else moveTreeFocus(e.currentTarget, 1);
                    } else if (e.key === "ArrowLeft") {
                      e.preventDefault();
                      if (hasChildren && expanded) setClosed([...closed, f.id]);
                      else if (f.parentId)
                        treeRef.current
                          ?.querySelector<HTMLButtonElement>(
                            `[data-folder-id="${f.parentId}"]`,
                          )
                          ?.focus();
                    } else if (e.key === "ArrowDown") {
                      e.preventDefault();
                      moveTreeFocus(e.currentTarget, 1);
                    } else if (e.key === "ArrowUp") {
                      e.preventDefault();
                      moveTreeFocus(e.currentTarget, -1);
                    }
                  }}
                >
                  <span className="tree-label">{f.name}</span>
                </button>
              )}
              <button
                className="tree-more"
                aria-label={`文件夹操作${f.name}`}
                aria-expanded={menu === f.id}
                aria-haspopup="menu"
                title={`${f.name}的操作`}
                type="button"
                onClick={(e) => {
                  menuAnchor.current = e.currentTarget;
                  setMenu(menu === f.id ? null : f.id);
                }}
              >
                <Icon name="more" />
              </button>
            </div>
            {menu === f.id && menuAnchor.current && (
              <AnchoredMenu
                anchor={menuAnchor.current}
                label={`${f.name}操作`}
                onClose={() => setMenu(null)}
              >
                <button role="menuitem" onClick={() => void createNote(f.id)}>
                  新建笔记
                </button>
                <button
                  role="menuitem"
                  onClick={() => {
                    setTransfer({ id: f.id, mode: "import" });
                    setMenu(null);
                  }}
                >
                  导入笔记到此目录
                </button>
                <button
                  role="menuitem"
                  onClick={() => {
                    setTransfer({ id: f.id, mode: "export" });
                    setMenu(null);
                  }}
                >
                  导出此目录及子目录
                </button>
                <button role="menuitem" onClick={() => begin(f.id)}>
                  新建子文件夹
                </button>
                <button
                  role="menuitem"
                  onClick={() => {
                    setEdit({ ...f });
                    setNew(false);
                    setMenu(null);
                    setError("");
                  }}
                >
                  重命名
                </button>
                <button
                  role="menuitem"
                  onClick={() => {
                    setMoving(f);
                    setTarget({ s: f.section, f: f.parentId });
                    setMenu(null);
                  }}
                >
                  移动到…
                </button>
                <button role="menuitem" onClick={() => hide(f.id)}>
                  {hidden.has(f.id) ? "恢复在目录树显示" : "在目录树中隐藏"}
                </button>
                <button
                  className="text-button danger"
                  role="menuitem"
                  onClick={() => {
                    setDeleting(f);
                    setMenu(null);
                  }}
                >
                  删除文件夹
                </button>
              </AnchoredMenu>
            )}
            {expanded && (
              <div role="group">
                {tree(f.id, depth + 1)}
                {noteNodes(f.id, depth + 1)}
              </div>
            )}
            {isNew && edit?.parentId === f.id && input}
          </div>
        );
      });
  const ids = deleting
    ? descendants(data!.folders, deleting.id)
    : new Set<string>();
  const notes = data!.notes.filter((n) => n.folderId && ids.has(n.folderId));
  return (
    <div ref={treeRef} className="folder-tree-inner">
      {transfer && (
        <DirectoryTransfer
          section={section}
          folderId={transfer.id}
          mode={transfer.mode}
          onClose={() => setTransfer(null)}
        />
      )}
      <div className="tree-toolbar">
        <strong>{sectionNames[section]}</strong>
        <button
          className="tree-tool"
          title="新建文件夹"
          aria-label="新建文件夹"
          onClick={() =>
            begin(
              data!.folders.some((f) => f.id === selectedFolderId)
                ? selectedFolderId
                : null,
            )
          }
        >
          <Icon name="plus" />
        </button>
        {foldable.length > 0 && (
          <button
            className="tree-tool tree-fold"
            aria-label={fold ? "折叠全部" : "展开全部"}
            title={fold ? "折叠全部" : "展开已载入的文件夹"}
            onClick={() => {
              setClosed(fold ? foldable : []);
              setQuery("");
            }}
          >
            {fold ? "收起" : "展开"}
          </button>
        )}
        {currentNoteId && (
          <button
            className="tree-tool"
            title="定位当前笔记"
            aria-label="定位当前笔记"
            onClick={() => {
              setQuery("");
              if (hidden.size) showHidden(true);
              reveal();
              requestAnimationFrame(() =>
                treeRef.current
                  ?.querySelector('[data-note-id="' + currentNoteId + '"]')
                  ?.scrollIntoView({ block: "nearest" }),
              );
            }}
          >
            <Icon name="locate" />
          </button>
        )}
      </div>
      {hidden.size > 0 && (
        <div className="tree-hidden-controls">
          <button
            className="text-button"
            aria-pressed={peek}
            onClick={() => {
              setQuery("");
              showHidden(!peek);
            }}
          >
            {peek ? "收起隐藏项" : "显示隐藏项"} · {hidden.size}
          </button>
          {peek && (
            <button className="text-button" onClick={() => hide()}>
              全部恢复
            </button>
          )}
        </div>
      )}
      <input
        className="form-input tree-search"
        aria-label="筛选目录和笔记"
        placeholder="筛选目录和笔记"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
      />
      <button
        className={`tree-row ${dropTarget === "root" ? "drop-target" : ""} ${selectedFolderId === "root" && !currentNoteId ? "active" : ""}`}
        type="button"
        title="查看分区全部笔记；拖放到此处可移到分区根目录"
        onDragOver={(e) => dragOver(e, null)}
        onDragLeave={() => setDropTarget(null)}
        onDrop={(e) => void drop(e, null)}
        onClick={() => open("root")}
      >
        <Icon name="folder" />
        全部笔记
      </button>
      <div
        role="tree"
        aria-label={`${sectionNames[section]}目录`}
        onKeyDown={(e) => {
          if (
            (e.key === "Home" || e.key === "End") &&
            (e.target as Element).closest(".tree-row")
          ) {
            const rows = treeRef.current?.querySelectorAll<HTMLButtonElement>(
              ".tree-items .tree-row",
            );
            if (rows?.length) {
              e.preventDefault();
              rows[e.key === "Home" ? 0 : rows.length - 1].focus();
            }
          }
        }}
        className="tree-items"
      >
        {tree(null)}
        {noteNodes(null, 0)}
      </div>
      {isNew && edit?.parentId === null && input}
      {section !== "inbox" && (
        <button
          className={`tree-row ${currentId === "favorites" ? "active" : ""}`}
          type="button"
          onClick={() => open("favorites")}
        >
          <Icon name="pin" />
          本分区收藏
        </button>
      )}
      <ErrorMessage message={error} />
      {noteMenu && (
        <NoteMenu
          note={noteMenu.note}
          anchor={noteMenu.anchor}
          onClose={() => setNoteMenu(null)}
          onRename={rename}
          onDetails={setDetailNote}
          treeAction={{
            hidden: hidden.has(noteMenu.note.id),
            toggle: () => hide(noteMenu.note.id),
          }}
        />
      )}
      {detailNote && (
        <NoteActions note={detailNote} onClose={() => setDetailNote(null)} />
      )}
      {moving && (
        <Modal
          title="移动文件夹"
          confirmDiscard
          onClose={() => setMoving(null)}
          footer={
            <button
              className="primary"
              disabled={busy}
              onClick={async () => {
                setBusy(true);
                setError("");
                try {
                  await run({
                    type: "folder.save",
                    folder: {
                      ...moving,
                      section: target.s,
                      parentId: target.f,
                    },
                  });
                  setMoving(null);
                  navigate(`/sections/${target.s}/folders/${moving.id}`);
                } catch (e) {
                  setError((e as Error).message);
                } finally {
                  setBusy(false);
                }
              }}
            >
              移动到此处
            </button>
          }
        >
          <p>{moving.name}</p>
          <ErrorMessage message={error} />
          <FolderSelect
            section={target.s}
            folderId={target.f}
            exclude={descendants(data!.folders, moving.id)}
            onChange={(s, f) => setTarget({ s, f })}
          />
        </Modal>
      )}
      {deleting && (
        <Modal
          title="删除文件夹"
          onClose={() => setDeleting(null)}
          footer={
            <>
              <button
                className="secondary"
                onClick={() => setDeleting(null)}
                data-autofocus
              >
                取消
              </button>
              <button
                className="danger-button"
                disabled={busy}
                onClick={async () => {
                  setBusy(true);
                  setError("");
                  try {
                    await run({ type: "folder.delete", id: deleting.id });
                    setDeleting(null);
                    open("root");
                  } catch (e) {
                    setError((e as Error).message);
                  } finally {
                    setBusy(false);
                  }
                }}
              >
                确认删除
              </button>
            </>
          }
        >
          <p>
            将删除“{deleting.name}”及 {ids.size} 个文件夹、{notes.length}{" "}
            篇笔记、
            {
              data!.assets.filter((a) => notes.some((n) => n.id === a.noteId))
                .length
            }{" "}
            个附件和相关历史移入回收站，可恢复。
          </p>
          <ErrorMessage message={error} />
        </Modal>
      )}
    </div>
  );
}

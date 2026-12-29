import { useState } from "react";
import { NoteMenu, RenameNote } from "./NoteMenu";
import { NoteActions } from "./NoteActions";
import { useNavigate } from "react-router-dom";
import { type Note } from "../data/types";
import { useLibrary } from "../data/context";
import { excerpt, folderPath, relativeTime } from "../lib/domain";
import { Icon, Empty } from "./Primitives";
export function NoteList({
  notes,
  dragNote,
  empty = "还没有笔记",
  showActions = false,
  compact = false,
  selected,
  onSelect,
}: {
  selected?: string[];
  onSelect?: (id: string, range: boolean) => void;
  notes: Note[];
  dragNote?: React.RefObject<Note | undefined>;
  empty?: string;
  showActions?: boolean;
  compact?: boolean;
}) {
  const { data } = useLibrary();
  const [menu, setMenu] = useState<{ note: Note; anchor: HTMLElement } | null>(
    null,
  );
  const [renaming, setRenaming] = useState<Note | null>(null);
  const [detail, setDetail] = useState<Note | null>(null);
  const navigate = useNavigate();
  const selection = new Set(selected);
  return (
    <>
      {notes.length ? (
        notes.map((n) => {
          const checked = selection.has(n.id);
          const path = n.displayPath || folderPath(data!.folders, n.folderId, n.section);
          return (
            <div
              className={`note-row-wrap ${checked ? "note-selected" : ""}`}
              key={n.id}
            >
              {onSelect && (
                <input
                  className="note-select"
                  type="checkbox"
                  aria-label={`选择笔记${n.title}`}
                  checked={checked}
                  onChange={() => {}}
                  onClick={(e) => onSelect(n.id, e.shiftKey)}
                />
              )}
              <button
                className="note-row"
                data-note-id={n.id}
                draggable
                onDragEnd={() => {
                  if (dragNote) dragNote.current = undefined;
                }}
                onDragStart={(e) => {
                  if (dragNote && !e.defaultPrevented) dragNote.current = n;
                  e.dataTransfer.setData(
                    "application/x-gulunote-tree",
                    JSON.stringify({ kind: "note", id: n.id }),
                  );
                  e.dataTransfer.effectAllowed = "move";
                }}
                onClick={(e) =>
                  onSelect
                    ? onSelect(n.id, e.shiftKey)
                    : navigate(`/notes/${n.id}`)
                }
                onContextMenu={(e) => {
                  e.preventDefault();
                  setMenu({ note: n, anchor: e.currentTarget });
                }}
                onKeyDown={(e) => {
                  if (e.key === "F2") {
                    e.preventDefault();
                    setRenaming(n);
                  }
                }}
              >
                <span className="row-title" title={n.title}>
                  {n.title}
                  {n.pinned && <Icon name="pin" />}
                  {n.favorite && (
                    <span title="已收藏" aria-label="已收藏">
                      ★
                    </span>
                  )}
                </span>
                {!compact && (
                  <p>
                    {excerpt(n.bodyLoaded === false ? n.excerpt || "" : n.body)}
                  </p>
                )}
                <span className="note-meta">
                  {n.archivedAt && <span className="tag">已归档</span>}
                  <span title={path}>{path}</span>
                  {n.tags.slice(0, 2).map((t) => (
                    <span className="tag" key={t}>
                      {t}
                    </span>
                  ))}
                  {n.contentInferred && (
                    <span className="tag">按历史更新时间回填</span>
                  )}
                  <time dateTime={n.updatedAt}>{relativeTime(n.updatedAt)}</time>
                </span>
              </button>
              {showActions && (
                <button
                  className="note-more"
                  aria-label={`${n.title}的更多操作`}
                  onClick={(e) => setMenu({ note: n, anchor: e.currentTarget })}
                >
                  <Icon name="more" />
                </button>
              )}
            </div>
          );
        })
      ) : (
        <Empty>{empty}</Empty>
      )}
      {menu && (
        <NoteMenu
          note={menu.note}
          anchor={menu.anchor}
          onClose={() => setMenu(null)}
          onRename={setRenaming}
          onDetails={setDetail}
        />
      )}
      {renaming && (
        <RenameNote note={renaming} onClose={() => setRenaming(null)} />
      )}
      {detail && <NoteActions note={detail} onClose={() => setDetail(null)} />}
    </>
  );
}

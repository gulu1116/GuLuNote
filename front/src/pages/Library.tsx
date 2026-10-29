import { resolveCreated } from "../data/repository";
import { useState, useEffect } from "react";
import { useNavigate, useParams, useLocation } from "react-router-dom";
import { useLibrary } from "../data/context";
import { type Note, type Section, sectionNames, uid } from "../data/types";
import { folderPath } from "../lib/domain";
import { FolderTree } from "../components/FolderTree";
import { FolderSelect } from "../components/FolderPicker";
export { FolderSelect } from "../components/FolderPicker";
import { TagEditor } from "../components/TagEditor";
import {
  ResizeHandle,
  usePanelWidth,
  useAvailableWidth,
} from "../components/ResizeHandle";
import { PageHead, Icon, Modal, ErrorMessage } from "../components/Primitives";
import { NoteList } from "../components/NoteList";
export function NoteActions({
  note,
  onClose,
}: {
  note: Note;
  onClose: () => void;
}) {
  const { data, run, notify } = useLibrary();
  const navigate = useNavigate();
  const [s, setS] = useState(note.section),
    [f, setF] = useState(note.folderId),
    [tags, setTags] = useState(note.tags),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [deleting, setDeleting] = useState(false);
  async function perform(fn: () => Promise<void>) {
    setBusy(true);
    try {
      await fn();
      onClose();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <Modal
      side
      confirmDiscard
      title="笔记操作"
      onClose={onClose}
      footer={
        <>
          <button
            className="danger text-button"
            disabled={busy}
            onClick={() => setDeleting(true)}
          >
            删除笔记
          </button>
          <button
            className="primary"
            disabled={busy}
            onClick={() =>
              void perform(() =>
                run({
                  type: "note.meta",
                  id: note.id,
                  patch: {
                    section: s,
                    folderId: f,
                    tags,
                  },
                }),
              )
            }
          >
            保存更改
          </button>
        </>
      }
    >
      <h3>{note.title}</h3>
      <ErrorMessage message={error} />
      {deleting ? (
        <div className="danger-zone">
          <p>删除“{note.title}”及其附件和手动历史？可从回收站恢复。</p>
          <button className="secondary" onClick={() => setDeleting(false)}>
            取消
          </button>{" "}
          <button
            className="danger-button"
            disabled={busy}
            onClick={() =>
              void perform(async () => {
                await run({ type: "note.delete", id: note.id });
                notify("笔记已移入回收站");
                navigate("/home");
              })
            }
          >
            确认删除
          </button>
        </div>
      ) : (
        <>
          <div className="action-row">
            <button
              className="secondary"
              disabled={busy}
              onClick={() =>
                void perform(() =>
                  run({
                    type: "note.meta",
                    id: note.id,
                    patch: {
                      archivedAt: note.archivedAt
                        ? null
                        : new Date().toISOString(),
                    },
                  }),
                )
              }
            >
              {note.archivedAt ? "取消归档" : "归档笔记"}
            </button>
            <button
              className="secondary"
              disabled={busy}
              onClick={() =>
                void perform(() =>
                  run({
                    type: "note.meta",
                    id: note.id,
                    patch: { pinned: !note.pinned },
                  }),
                )
              }
            >
              {note.pinned ? "取消置顶" : "置顶笔记"}
            </button>
            {note.section !== "inbox" && (
              <button
                className="secondary"
                disabled={busy}
                onClick={() =>
                  void perform(() =>
                    run({
                      type: "note.meta",
                      id: note.id,
                      patch: { favorite: !note.favorite },
                    }),
                  )
                }
              >
                {note.favorite ? "取消收藏" : "收藏笔记"}
              </button>
            )}
          </div>
          <hr />
          <FolderSelect
            section={s}
            folderId={f}
            onChange={(s, f) => {
              setS(s);
              setF(f);
            }}
          />
          {s === "inbox" && note.favorite && (
            <p className="inline-note">移到待整理后会取消收藏。</p>
          )}
          <TagEditor
            value={tags}
            onChange={setTags}
            suggestions={[...new Set(data!.notes.flatMap((n) => n.tags))]}
          />
        </>
      )}
    </Modal>
  );
}
export function Library() {
  const { data, run } = useLibrary();
  const { section: raw, folderId: folderRaw } = useParams();
  const location = useLocation(),
    navigate = useNavigate();
  const archivedOnly = location.pathname === "/archive";
  const all = location.pathname === "/library" || archivedOnly;
  const [showArchived, setShowArchived] = useState(false);
  const section: Section =
    location.pathname === "/inbox"
      ? "inbox"
      : raw && raw in sectionNames
        ? (raw as Section)
        : "work";
  const folderId = folderRaw || "root",
    d = data!;
  const [sort, setSort] = useState("time"),
    [note, setNote] = useState<Note | null>(null),
    [showTree, setShowTree] = useState(false),
    [limit, setLimit] = useState(30);
  const availableWidth = useAvailableWidth(".workspace");
  const [width, setWidth] = usePanelWidth(
    "folders",
    210,
    150,
    Math.max(150, Math.min(440, availableWidth - 360)),
  );
  const [selected, setSelected] = useState<string[]>([]);
  const [anchor, setAnchor] = useState<string>();
  const current = d.folders.find((f) => f.id === folderId);
  const rows = d.notes
    .filter((n) =>
      archivedOnly ? !!n.archivedAt : showArchived || !n.archivedAt,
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
          : a.title.localeCompare(b.title, "zh")),
    );
  useEffect(() => {
    setSelected([]);
    setAnchor(undefined);
  }, [folderId, section, archivedOnly, showArchived]);
  const visibleIds = rows.map((n) => n.id).join(",");
  useEffect(() => {
    setSelected((old) => old.filter((id) => rows.some((n) => n.id === id)));
  }, [visibleIds]);
  const children =
    all || folderId === "favorites"
      ? []
      : d.folders.filter(
          (f) => f.section === section && f.parentId === (current?.id || null),
        );
  const create = async () => {
    const id = uid();
    try {
      await run({
        type: "note.create",
        note: {
          id,
          title: "未命名笔记",
          body: "",
          section: all ? "inbox" : section,
          folderId: current?.id || null,
          tags: [],
          favorite: false,
          pinned: false,
          revision: 1,
          createdAt: new Date().toISOString(),
          updatedAt: new Date().toISOString(),
        },
      });
      navigate("/notes/" + resolveCreated(id));
    } catch {
      /* 全局保留错误。 */
    }
  };
  return (
    <section className="content-panel">
      <PageHead
        kicker=""
        title={
          archivedOnly
            ? "已归档"
            : all
              ? "全部笔记"
              : current?.name || sectionNames[section]
        }
        description={`${rows.length} 篇笔记`}
        action={
          <button className="primary" onClick={() => void create()}>
            <Icon name="plus" />
            新建笔记
          </button>
        }
      />
      {!all && (
        <button
          className="secondary mobile-folder-toggle"
          onClick={() => setShowTree(!showTree)}
        >
          选择目录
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
          <div className="list-toolbar">
            <button
              className="secondary"
              onClick={() => setSelected(rows.slice(0, 20).map((n) => n.id))}
            >
              选择前 20 篇
            </button>
            {selected.length > 0 && (
              <>
                <span>已选 {selected.length} 篇</span>
                <button
                  className="primary"
                  onClick={() =>
                    navigate(`/organize?notes=${selected.join(",")}`)
                  }
                >
                  整理选中笔记
                </button>
                <button className="text-button" onClick={() => setSelected([])}>
                  取消选择
                </button>
              </>
            )}
            {!archivedOnly && (
              <label className="checkline">
                <input
                  type="checkbox"
                  checked={showArchived}
                  onChange={(e) => setShowArchived(e.target.checked)}
                />
                显示已归档
              </label>
            )}
            <span>
              {all
                ? "所有分区"
                : folderPath(d.folders, current?.id || null, section)}
            </span>
            <select
              className="secondary"
              aria-label="笔记排序"
              value={sort}
              onChange={(e) => setSort(e.target.value)}
            >
              <option value="time">修改时间 ↓</option>
              <option value="title">标题 A–Z</option>
            </select>
          </div>
          {!rows.length && (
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
          <div className="note-list">
            <NoteList
              selected={selected}
              onSelect={(id, range) => {
                let ids = [id];
                if (range && anchor) {
                  const start = rows.findIndex((n) => n.id === anchor),
                    end = rows.findIndex((n) => n.id === id);
                  if (start >= 0 && end >= 0)
                    ids = rows
                      .slice(Math.min(start, end), Math.max(start, end) + 1)
                      .map((n) => n.id);
                }
                setSelected((old) =>
                  old.includes(id) && !range
                    ? old.filter((n) => n !== id)
                    : [...new Set([...old, ...ids])].slice(0, 20),
                );
                setAnchor(id);
              }}
              notes={rows.slice(0, limit)}
              onMore={setNote}
              empty={
                children.length
                  ? "本层没有笔记，可打开上方的子文件夹。"
                  : "还没有笔记。可直接新建或从设置中导入。"
              }
            />
          </div>
          {rows.length > limit && (
            <button
              className="text-button"
              onClick={() => setLimit(limit + 30)}
            >
              加载更多
            </button>
          )}
        </div>
      </div>
      {note && <NoteActions note={note} onClose={() => setNote(null)} />}
    </section>
  );
}

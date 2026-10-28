import { resolveCreated } from '../data/repository';
import { useState } from "react";
import { useNavigate, useParams, useLocation } from "react-router-dom";
import { useLibrary } from "../data/context";
import {
  type Folder,
  type Note,
  type Section,
  sectionNames,
  uid,
} from "../data/types";
import { descendants, folderPath } from "../lib/domain";
import {
  PageHead,
  Icon,
  Modal,
  ErrorMessage,
  Form,
} from "../components/Primitives";
import { NoteList } from "../components/NoteList";
export function FolderSelect({
  section,
  folderId,
  onChange,
  exclude,
}: {
  section: Section;
  folderId: string | null;
  onChange: (s: Section, f: string | null) => void;
  exclude?: Set<string>;
}) {
  const { data } = useLibrary();
  return (
    <>
      <label>
        分区
        <select
          className="form-input"
          value={section}
          onChange={(e) => onChange(e.target.value as Section, null)}
        >
          {Object.entries(sectionNames).map(([id, name]) => (
            <option key={id} value={id}>
              {name}
            </option>
          ))}
        </select>
      </label>
      <label>
        目录
        <select
          className="form-input"
          value={folderId || ""}
          onChange={(e) => onChange(section, e.target.value || null)}
        >
          <option value="">分区根目录</option>
          {data!.folders
            .filter((f) => f.section === section && !exclude?.has(f.id))
            .map((f) => (
              <option key={f.id} value={f.id}>
                {folderPath(data!.folders, f.id, section)}
              </option>
            ))}
        </select>
      </label>
    </>
  );
}
export function NoteActions({
  note,
  onClose,
}: {
  note: Note;
  onClose: () => void;
}) {
  const { run, notify } = useLibrary();
  const navigate = useNavigate();
  const [s, setS] = useState(note.section),
    [f, setF] = useState(note.folderId),
    [tags, setTags] = useState(note.tags.join("，")),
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
                    tags: tags
                      .split(/[,，]/)
                      .map((x) => x.trim())
                      .filter(Boolean),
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
          <p>删除“{note.title}”及其附件和手动历史？删除后不可直接找回。</p>
          <button className="secondary" onClick={() => setDeleting(false)}>
            取消
          </button>{" "}
          <button
            className="danger-button"
            disabled={busy}
            onClick={() =>
              void perform(async () => {
                await run({ type: "note.delete", id: note.id });
                notify("笔记已删除");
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
          <label>
            标签（用逗号分隔）
            <input
              className="form-input"
              value={tags}
              onChange={(e) => setTags(e.target.value)}
            />
          </label>
        </>
      )}
    </Modal>
  );
}
function FolderDialog({
  folder,
  onClose,
  isNew,
}: {
  folder: Folder;
  isNew: boolean;
  onClose: () => void;
}) {
  const { data, run } = useLibrary();
  const navigate = useNavigate();
  const [draft, setDraft] = useState(folder),
    [error, setError] = useState(""),
    [deleting, setDeleting] = useState(false),
    [busy, setBusy] = useState(false);
  const ids = descendants(data!.folders, folder.id),
    notes = data!.notes.filter((n) => n.folderId && ids.has(n.folderId));
  const save = async () => {
    setBusy(true);
    try {
      await run({
        type: "folder.save",
        folder: { ...draft, name: draft.name.trim() },
      });
      navigate(`/sections/${draft.section}/folders/${resolveCreated(draft.id)}`);
      onClose();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <Modal
      title={isNew ? "新建目录" : "管理目录"}
      onClose={onClose}
      footer={
        <>
          <button
            className="text-button danger"
            disabled={isNew || busy}
            onClick={() => setDeleting(true)}
          >
            删除目录
          </button>
          <button
            className="primary"
            disabled={busy}
            onClick={() => void save()}
          >
            保存目录
          </button>
        </>
      }
    >
      <ErrorMessage message={error} />
      {deleting ? (
        <>
          <p>
            将删除 {ids.size} 个目录、{notes.length} 篇笔记和{" "}
            {
              data!.assets.filter((a) => notes.some((n) => n.id === a.noteId))
                .length
            }{" "}
            个附件，以及相关手动历史。删除后不可直接找回。
          </p>
          <button className="secondary" onClick={() => setDeleting(false)}>
            取消
          </button>{" "}
          <button
            className="danger-button"
            disabled={busy}
            onClick={async () => {
              setBusy(true);
              try {
                await run({ type: "folder.delete", id: folder.id });
                navigate(`/sections/${folder.section}/folders/root`);
                onClose();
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
      ) : (
        <Form onSubmit={() => void save()}>
          <label>
            目录名称
            <input
              autoComplete="off"
              className="form-input"
              value={draft.name}
              onChange={(e) => setDraft({ ...draft, name: e.target.value })}
              required
            />
          </label>
          <FolderSelect
            section={draft.section}
            folderId={draft.parentId}
            exclude={ids}
            onChange={(section, parentId) =>
              setDraft({ ...draft, section, parentId })
            }
          />
          <button type="submit" className="visually-hidden" tabIndex={-1}>
            保存目录
          </button>
        </Form>
      )}
    </Modal>
  );
}
export function Library() {
  const { data, run } = useLibrary();
  const { section: raw, folderId: folderRaw } = useParams();
  const location = useLocation(),
    navigate = useNavigate();
  const section: Section =
    location.pathname === "/inbox"
      ? "inbox"
      : raw && raw in sectionNames
        ? (raw as Section)
        : "work";
  const folderId = folderRaw || "root";
  const d = data!;
  const [sort, setSort] = useState("time"),
    [note, setNote] = useState<Note | null>(null),
    [folder, setFolder] = useState<{ value: Folder; isNew: boolean } | null>(
      null,
    ),
    [showTree, setShowTree] = useState(false),
    [limit, setLimit] = useState(30);
  const current = d.folders.find((f) => f.id === folderId);
  const rows = d.notes
    .filter(
      (n) =>
        n.section === section &&
        (folderId === "favorites"
          ? n.favorite
          : folderId === "root" || n.folderId === folderId),
    )
    .sort(
      (a, b) =>
        Number(b.pinned) - Number(a.pinned) ||
        (sort === "time"
          ? b.updatedAt.localeCompare(a.updatedAt)
          : a.title.localeCompare(b.title, "zh")),
    );
  const tree = (parentId: string | null, depth = 0): React.ReactNode =>
    d.folders
      .filter((f) => f.section === section && f.parentId === parentId)
      .map((f) => (
        <div key={f.id}>
          <div className="folder-tree-line">
            <button
              className={`tree-row ${f.id === folderId ? "active" : ""}`}
              style={{ paddingLeft: 10 + Math.min(depth, 5) * 12 }}
              onClick={() => navigate(`/sections/${section}/folders/${f.id}`)}
              title={folderPath(d.folders, f.id, section)}
            >
              › {f.name}
            </button>
            <button
              className="tree-more"
              aria-label={`管理目录${f.name}`}
              onClick={() => setFolder({ value: f, isNew: false })}
            >
              ···
            </button>
          </div>
          {tree(f.id, depth + 1)}
        </div>
      ));
  const create = async () => {
    const id = uid();
    try {
      await run({
        type: "note.create",
        note: {
          id,
          title: "未命名笔记",
          body: "",
          section,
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
    } catch {}
  };
  return (
    <section className="content-panel glass">
      <PageHead
        kicker="YOUR LIBRARY"
        title={sectionNames[section]}
        description={
          section === "inbox"
            ? "这里先放下，还不必立刻决定。"
            : "把资料放进清楚的目录，也给新的想法留一点空间。"
        }
        action={
          <button className="primary" onClick={() => void create()}>
            <Icon name="plus" />
            新建笔记
          </button>
        }
      />
      <button
        className="secondary mobile-folder-toggle"
        onClick={() => setShowTree(!showTree)}
      >
        选择目录
      </button>
      <div className="library-layout">
        <aside className={`folder-tree ${showTree ? "expanded" : ""}`}>
          <strong>{sectionNames[section]}</strong>
          <button
            className={`tree-row ${folderId === "root" ? "active" : ""}`}
            onClick={() =>
              navigate(
                section === "inbox"
                  ? "/inbox"
                  : `/sections/${section}/folders/root`,
              )
            }
          >
            全部笔记
          </button>
          {tree(null)}
          {section !== "inbox" && (
            <button
              className={`tree-row ${folderId === "favorites" ? "active" : ""}`}
              onClick={() => navigate(`/sections/${section}/folders/favorites`)}
            >
              ☆ 本分区收藏
            </button>
          )}
          <button
            className="text-button"
            onClick={() =>
              setFolder({
                value: {
                  id: uid(),
                  name: "",
                  section,
                  parentId: current?.id || null,
                },
                isNew: true,
              })
            }
          >
            + 新建目录
          </button>
        </aside>
        <div className="library-content">
          <div className="list-toolbar">
            <span title={folderPath(d.folders, current?.id || null, section)}>
              {folderId === "favorites"
                ? `${sectionNames[section]} / 本分区收藏`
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
          <div className="note-list">
            <NoteList notes={rows.slice(0, limit)} onMore={setNote} />
          </div>
          {rows.length > limit && (
            <button
              className="text-button"
              onClick={() => setLimit(limit + 30)}
            >
              加载更多
            </button>
          )}
          {section === "inbox" && (
            <p className="inline-note">
              整理方式：手动选择目录，或主动发起 AI 分析后确认建议。
            </p>
          )}
        </div>
      </div>
      {note && <NoteActions note={note} onClose={() => setNote(null)} />}{" "}
      {folder && (
        <FolderDialog
          key={folder.value.id}
          folder={folder.value}
          isNew={folder.isNew}
          onClose={() => setFolder(null)}
        />
      )}
    </section>
  );
}

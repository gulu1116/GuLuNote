import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useLibrary } from "../data/context";
import { resolveCreated } from "../data/repository";
import { type Folder, type Section, sectionNames, uid } from "../data/types";
import { descendants, folderPath } from "../lib/domain";
import { ErrorMessage, Modal } from "./Primitives";
import { FolderSelect } from "./FolderPicker";

export function FolderTree({
  section,
  currentId,
  onOpen,
}: {
  section: Section;
  currentId: string;
  onOpen?: (id: string) => void;
}) {
  const { data, run } = useLibrary();
  const navigate = useNavigate();
  const [closed, setClosed] = useState<string[]>(() => {
    try {
      return JSON.parse(
        localStorage.getItem(`gulunote.folders.${section}`) || "[]",
      );
    } catch {
      return [];
    }
  });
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
  useEffect(() => {
    const ancestors = new Set<string>();
    let folder = data!.folders.find((f) => f.id === currentId);
    while (folder?.parentId && !ancestors.has(folder.parentId)) {
      ancestors.add(folder.parentId);
      folder = data!.folders.find((f) => f.id === folder!.parentId);
    }
    setClosed((old) => old.filter((id) => !ancestors.has(id)));
  }, [currentId, section]);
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
    setEdit({ id: uid(), name: "", section, parentId });
    setNew(true);
    setMenu(null);
    setError("");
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
  const tree = (parent: string | null, depth = 0): React.ReactNode =>
    data!.folders
      .filter((f) => f.section === section && f.parentId === parent)
      .map((f) => {
        const hasChildren = data!.folders.some((c) => c.parentId === f.id);
        const expanded = !closed.includes(f.id);
        return (
          <div key={f.id}>
            <div
              className="folder-tree-line"
              style={{ paddingLeft: Math.min(depth, 8) * 10 }}
              onContextMenu={(e) => {
                e.preventDefault();
                setMenu(f.id);
              }}
            >
              <button
                className="tree-toggle"
                aria-label={`${expanded ? "折叠" : "展开"}${f.name}`}
                aria-expanded={expanded}
                disabled={!hasChildren}
                onClick={() =>
                  setClosed(
                    expanded
                      ? [...closed, f.id]
                      : closed.filter((id) => id !== f.id),
                  )
                }
              >
                {hasChildren ? (expanded ? "⌄" : "›") : "·"}
              </button>
              {edit?.id === f.id && !isNew ? (
                input
              ) : (
                <button
                  className={`tree-row ${currentId === f.id ? "active" : ""}`}
                  title={folderPath(data!.folders, f.id, section)}
                  onClick={() => open(f.id)}
                >
                  {f.name}
                </button>
              )}
              <button
                className="tree-more"
                aria-label={`文件夹操作${f.name}`}
                aria-expanded={menu === f.id}
                onClick={() => setMenu(menu === f.id ? null : f.id)}
              >
                ···
              </button>
            </div>
            {menu === f.id && (
              <div
                className="folder-menu"
                role="group"
                aria-label={`${f.name}操作`}
              >
                <button onClick={() => begin(f.id)}>新建子文件夹</button>
                <button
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
                  onClick={() => {
                    setMoving(f);
                    setTarget({ s: f.section, f: f.parentId });
                    setMenu(null);
                  }}
                >
                  移动到…
                </button>
                <button
                  className="text-button danger"
                  onClick={() => {
                    setDeleting(f);
                    setMenu(null);
                  }}
                >
                  删除文件夹
                </button>
              </div>
            )}
            {expanded && tree(f.id, depth + 1)}
            {isNew && edit?.parentId === f.id && input}
          </div>
        );
      });
  const ids = deleting
    ? descendants(data!.folders, deleting.id)
    : new Set<string>();
  const notes = data!.notes.filter((n) => n.folderId && ids.has(n.folderId));
  return (
    <>
      <strong>{sectionNames[section]}</strong>
      <button
        className={`tree-row ${currentId === "root" ? "active" : ""}`}
        onClick={() => open("root")}
      >
        全部笔记
      </button>
      {tree(null)}
      {isNew && edit?.parentId === null && input}
      {section !== "inbox" && (
        <button
          className={`tree-row ${currentId === "favorites" ? "active" : ""}`}
          onClick={() => open("favorites")}
        >
          ☆ 本分区收藏
        </button>
      )}
      <button
        className="text-button"
        onClick={() =>
          begin(
            data!.folders.some((f) => f.id === currentId) ? currentId : null,
          )
        }
      >
        + 新建文件夹
      </button>
      <ErrorMessage message={error} />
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
            个附件和相关历史。没有回收站。
          </p>
          <ErrorMessage message={error} />
        </Modal>
      )}
    </>
  );
}

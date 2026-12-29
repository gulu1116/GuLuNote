import { copyText } from "../lib/clipboard";
import { isCancelled } from "../lib/confirm";
import { exportServer } from "../data/exports";
import { ensureServerNote } from "../data/server";
import { savePendingEditor } from "../data/pending-editor";
import { demoMode } from "../data/repository";
import { exportNote } from "../lib/export";
import { ReferenceContext } from "./WorkspaceTools";
import { useContext, useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { type Note } from "../data/types";
import { useLibrary } from "../data/context";
import { AnchoredMenu, ErrorMessage, Modal } from "./Primitives";

export function NoteMenu({
  note,
  anchor,
  onClose,
  onRename,
  onDetails,
  treeAction,
}: {
  note: Note;
  anchor: HTMLElement;
  onClose: () => void;
  onRename: (note: Note) => void;
  onDetails: (note: Note) => void;
  treeAction?: { hidden: boolean; toggle: () => void };
}) {
  const { data, run, notify, replace } = useLibrary();
  const reference = useContext(ReferenceContext);
  const current = data!.notes.find((n) => n.id === note.id) || note;
  const navigate = useNavigate();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    if (demoMode || current.origin) return;
    let active = true;
    void ensureServerNote(note.id)
      .then((next) => {
        if (active) replace(next);
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [note.id]);
  const act = async (action: () => Promise<unknown>) => {
    setBusy(true);
    setError("");
    try {
      await action();
      onClose();
    } catch (e) {
      if (isCancelled(e)) onClose();
      else setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <AnchoredMenu
      anchor={anchor}
      label={`${current.title}操作`}
      onClose={onClose}
      closeOnSelect={false}
    >
      <ErrorMessage message={error} />
      <button
        role="menuitem"
        onClick={() => {
          navigate(`/notes/${note.id}`);
          onClose();
        }}
      >
        打开笔记
      </button>
      {reference && (
        <button
          role="menuitem"
          disabled={busy}
          onClick={() => {
            onClose();
            reference(note.id, anchor);
          }}
        >
          并排阅读
        </button>
      )}
      <button
        role="menuitem"
        disabled={busy}
        onClick={() => {
          onClose();
          navigate("/assistant?notes=" + encodeURIComponent(note.id));
        }}
      >
        用这篇笔记提问
      </button>
      <hr className="menu-divider" />
      <button
        role="menuitem"
        disabled={busy || (!demoMode && !current.origin)}
        onClick={() => {
          onRename(current);
          onClose();
        }}
      >
        重命名
      </button>
      <button
        role="menuitem"
        disabled={busy || (!demoMode && !current.origin)}
        onClick={() => {
          onDetails(current);
          onClose();
        }}
      >
        移动与标签…
      </button>
      <button
        role="menuitem"
        disabled={busy || (!demoMode && !current.origin)}
        onClick={() =>
          void act(() =>
            run({
              type: "note.meta",
              original: current,
              id: note.id,
              patch: { pinned: !current.pinned },
            }),
          )
        }
      >
        {current.pinned ? "取消置顶" : "置顶笔记"}
      </button>
      {current.section !== "inbox" && (
        <button
          role="menuitem"
          disabled={busy || (!demoMode && !current.origin)}
          onClick={() =>
            void act(() =>
              run({
                type: "note.meta",
                original: current,
                id: note.id,
                patch: { favorite: !current.favorite },
              }),
            )
          }
        >
          {current.favorite ? "取消收藏" : "收藏笔记"}
        </button>
      )}
      <hr className="menu-divider" />
      <button
        role="menuitem"
        disabled={busy}
        onClick={() =>
          void act(async () => {
            await savePendingEditor(note.id);
            if (demoMode) await exportNote(current, data!);
            else await exportServer("note_markdown", note.id);
          })
        }
      >
        导出 Markdown / 附件包
      </button>
      {!demoMode && (
        <button
          role="menuitem"
          disabled={busy}
          onClick={() =>
            void act(async () => {
              await savePendingEditor(note.id);
              await exportServer("note_pdf", note.id);
            })
          }
        >
          导出 PDF
        </button>
      )}
      <button
        role="menuitem"
        onClick={() => {
          navigate(`/notes/${note.id}?analysis=1`);
          onClose();
        }}
      >
        AI 归类
      </button>
      <button
        role="menuitem"
        onClick={() =>
          void act(async () => {
            await copyText(`${location.origin}/notes/${note.id}`);
            notify("笔记链接已复制");
          })
        }
      >
        复制笔记链接
      </button>
      {treeAction && (
        <button
          role="menuitem"
          onClick={() => {
            onClose();
            treeAction.toggle();
          }}
        >
          {treeAction.hidden ? "恢复在目录树显示" : "在目录树中隐藏"}
        </button>
      )}
      <hr className="menu-divider" />
      <button
        role="menuitem"
        className="danger"
        disabled={busy}
        onClick={() =>
          void act(async () => {
            // 先收起菜单，确认框不压在菜单上；失败原因由全局提示显示。
            onClose();
            await run({ type: "note.delete", id: note.id });
            notify("笔记已移入回收站，可恢复");
            if (location.pathname === `/notes/${note.id}`)
              navigate(
                current.section === "inbox"
                  ? "/inbox"
                  : `/sections/${current.section}/folders/${current.folderId || "root"}`,
              );
          })
        }
      >
        移入回收站
      </button>
    </AnchoredMenu>
  );
}

export function RenameNote({
  note,
  onClose,
}: {
  note: Note;
  onClose: () => void;
}) {
  const { run } = useLibrary();
  const [title, setTitle] = useState(note.title),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  return (
    <Modal title="重命名笔记" onClose={onClose}>
      <form
        onSubmit={async (e) => {
          e.preventDefault();
          setBusy(true);
          setError("");
          try {
            await run({
              type: "note.rename",
              original: note,
              id: note.id,
              title,
            });
            onClose();
          } catch (e) {
            setError((e as Error).message);
          } finally {
            setBusy(false);
          }
        }}
      >
        <input
          className="form-input"
          aria-label="笔记名称"
          autoFocus
          maxLength={512}
          required
          value={title}
          onChange={(e) => setTitle(e.target.value)}
        />
        <ErrorMessage message={error} />
        <button className="primary" disabled={busy || !title.trim()}>
          保存名称
        </button>
      </form>
    </Modal>
  );
}

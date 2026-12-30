import { findNote } from "../lib/domain";
import { formSubmit, bindValue } from "./options";
import { menuItem } from "./buttons";
import { noteFolderRoute } from "../lib/routes";
import { useSubmission } from "../hooks/submission";
import { observeResult } from "../lib/observe";
import { patchNote } from "../data/commands";
import { NoteActions, NoteFlags } from "./NoteActions";
import { copyText } from "../lib/clipboard";
import { exportServer } from "../data/jobs";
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

type TreeAction = { hidden: ReadonlySet<string>; toggle: (id: string) => void };

export function useNoteMenu(onRename: (note: Note) => void, treeAction?: TreeAction) {
  const [menu, open] = useState<{ note: Note; anchor: HTMLElement } | null>(null);
  const [detail, show] = useState<Note | null>(null);
  return {
    open,
    row(note: Note, navigate?: React.KeyboardEventHandler<HTMLButtonElement>) {
      return {
        onContextMenu(e: React.MouseEvent<HTMLButtonElement>) {
          e.preventDefault();
          open({ note, anchor: e.currentTarget });
        },
        onKeyDown(e: React.KeyboardEvent<HTMLButtonElement>) {
          if (e.key !== "F2") return navigate?.(e);
          e.preventDefault();
          onRename(note);
        },
      };
    },
    menu: menu && (
      <NoteMenu
        {...menu}
        onClose={() => open(null)}
        onRename={onRename}
        onDetails={show}
        treeAction={treeAction}
      />
    ),
    details: detail && <NoteActions note={detail} onClose={() => show(null)} />,
  };
}

function NoteMenu({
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
  treeAction?: TreeAction;
}) {
  const { data, run, notify, replace } = useLibrary();
  const reference = useContext(ReferenceContext);
  const current = findNote(data!.notes, note.id) || note;
  const navigate = useNavigate();
  const { busy, error, setError, submit } = useSubmission();
  useEffect(() => {
    if (demoMode || current.origin) return;
    return observeResult(ensureServerNote(note.id), replace, (e) =>
      setError(e.message),
    );
  }, [note.id]);
  const act = (action: () => Promise<unknown>) => submit(action, onClose, onClose);
  const locked = busy || (!demoMode && !current.origin);
  const download = (kind: "note_markdown" | "note_pdf") =>
    void act(async () => {
      await savePendingEditor(note.id);
      if (demoMode) await exportNote(current, data!);
      else await exportServer(kind, note.id);
    });
  return (
    <AnchoredMenu
      anchor={anchor}
      label={`${current.title}操作`}
      onClose={onClose}
      closeOnSelect={false}
    >
      <ErrorMessage message={error} />
      {menuItem("打开笔记", () => {
        navigate(`/notes/${note.id}`);
        onClose();
      })}
      {reference &&
        menuItem(
          "并排阅读",
          () => {
            onClose();
            reference(note.id, anchor);
          },
          busy,
        )}
      {menuItem(
        "用这篇笔记提问",
        () => {
          onClose();
          navigate("/assistant?notes=" + encodeURIComponent(note.id));
        },
        busy,
      )}
      <hr className="menu-divider" />
      {menuItem(
        "重命名",
        () => {
          onRename(current);
          onClose();
        },
        locked,
      )}
      {menuItem(
        "移动与标签…",
        () => {
          onDetails(current);
          onClose();
        },
        locked,
      )}
      <NoteFlags
        menu
        note={current}
        disabled={locked}
        change={(patch) => void act(() => run(patchNote(current, patch)))}
      />
      <hr className="menu-divider" />
      {menuItem(
        "导出 Markdown / 附件包",
        () => download("note_markdown"),
        busy,
      )}
      {!demoMode && menuItem("导出 PDF", () => download("note_pdf"), busy)}
      {menuItem("AI 归类", () => {
        navigate(`/notes/${note.id}?analysis=1`);
        onClose();
      })}
      {menuItem(
        "复制笔记链接",
        () =>
          void act(async () => {
            await copyText(`${location.origin}/notes/${note.id}`);
            notify("笔记链接已复制");
          }),
      )}
      {treeAction &&
        menuItem(
          treeAction.hidden.has(note.id)
            ? "恢复在目录树显示"
            : "在目录树中隐藏",
          () => {
            onClose();
            treeAction.toggle(note.id);
          },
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
                  : noteFolderRoute(current),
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
  const [title, setTitle] = useState(note.title);
  const { busy, error, submit } = useSubmission();
  return (
    <Modal title="重命名笔记" onClose={onClose}>
      <form
        onSubmit={formSubmit(() => {
          return submit(
            () =>
              run({ type: "note.rename", original: note, id: note.id, title }),
            onClose,
          );
        })}
      >
        <input
          className="form-input"
          aria-label="笔记名称"
          autoFocus
          maxLength={512}
          required
          {...bindValue(title, setTitle)}
        />
        <ErrorMessage message={error} />
        <button className="primary" disabled={busy || !title.trim()}>
          保存名称
        </button>
      </form>
    </Modal>
  );
}

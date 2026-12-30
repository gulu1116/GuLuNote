import {
  dangerButton,
  menuItem,
  primaryButton,
  secondaryButton,
} from "./buttons";
import { useSubmission } from "../hooks/submission";
import { useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useLibrary } from "../data/context";
import { patchNote } from "../data/commands";
import type { Note, NotePatch } from "../data/types";
import { noteTags } from "../lib/tags";
import { Modal, ErrorMessage } from "./Primitives";
import { FolderSelect } from "./FolderPicker";
import { TagEditor } from "./TagEditor";

export function NoteFlags({
  note,
  disabled,
  change,
  menu,
}: {
  note: Note;
  disabled: boolean;
  change: (patch: NotePatch) => void;
  menu?: boolean;
}) {
  const flagButton = menu ? menuItem : secondaryButton;
  return (
    <>
      {flagButton(
        note.pinned ? "取消置顶" : "置顶笔记",
        () => change({ pinned: !note.pinned }),
        disabled,
      )}
      {note.section !== "inbox" &&
        flagButton(
          note.favorite ? "取消收藏" : "收藏笔记",
          () => change({ favorite: !note.favorite }),
          disabled,
        )}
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
  const { data, run, notify } = useLibrary();
  const [original] = useState(note);
  const notes = data!.notes;
  const suggestions = useMemo(() => noteTags(notes), [notes]);
  const navigate = useNavigate();
  const [s, setS] = useState(note.section),
    [f, setF] = useState(note.folderId),
    [tags, setTags] = useState(note.tags),
    [deleting, setDeleting] = useState(false);
  const { busy, error, submit } = useSubmission({ clearOnStart: false });
  const perform = (fn: () => Promise<void>) => submit(fn, onClose, "ignore");
  const change = (patch: NotePatch) =>
    void perform(() => run(patchNote(note, patch, original)));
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
          {primaryButton(
            "保存更改",
            () => change({ section: s, folderId: f, tags }),
            busy,
          )}
        </>
      }
    >
      <h3>{note.title}</h3>
      <ErrorMessage message={error} />
      {deleting ? (
        <div className="danger-zone">
          <p>删除“{note.title}”及其附件和手动历史？可从回收站恢复。</p>
          {secondaryButton("取消", () => setDeleting(false))}{" "}
          {dangerButton(
            "确认删除",
            () =>
              void perform(async () => {
                await run({ type: "note.delete", id: note.id });
                notify("笔记已移入回收站");
                navigate("/home");
              }),
            busy,
          )}
        </div>
      ) : (
        <>
          <div className="action-row">
            {secondaryButton(
              note.archivedAt ? "取消归档" : "归档笔记",
              () =>
                change({
                  archivedAt: note.archivedAt ? null : new Date().toISOString(),
                }),
              busy,
            )}
            <NoteFlags note={note} disabled={busy} change={change} />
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
          <TagEditor value={tags} onChange={setTags} suggestions={suggestions} />
        </>
      )}
    </Modal>
  );
}

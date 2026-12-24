import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { useLibrary } from "../data/context";
import { type Note } from "../data/types";
import { isCancelled } from "../lib/confirm";
import { Modal, ErrorMessage } from "./Primitives";
import { FolderSelect } from "./FolderPicker";
import { TagEditor } from "./TagEditor";

export function NoteActions({
  note,
  onClose,
}: {
  note: Note;
  onClose: () => void;
}) {
  const { data, run, notify } = useLibrary();
  const [original] = useState(note);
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
      if (!isCancelled(e)) setError((e as Error).message);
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
                  original,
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
                    original,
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
                    original,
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
                      original,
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

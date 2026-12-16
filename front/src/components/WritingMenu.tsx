import { useState } from "react";
import { useLibrary } from "../data/context";
import { resolveCreated } from "../data/repository";
import { prepareLeave } from "../data/pending-editor";
import { type Note, uid } from "../data/types";
import { folderPath } from "../lib/domain";
import { autoLink, blocks, type WritingCommand } from "../lib/writing-commands";
import { ErrorMessage, Modal } from "./Primitives";

export function WritingMenu({
  command,
  note,
  onClose,
}: {
  command: WritingCommand;
  note: Note;
  onClose: () => void;
}) {
  const { data, run } = useLibrary();
  const [query, setQuery] = useState(""),
    [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  const needle = query.trim().toLocaleLowerCase();
  const references = data!.notes
    .filter(
      (n) => n.id !== note.id && n.title.toLocaleLowerCase().includes(needle),
    )
    .slice(0, 30);
  function apply(text: string) {
    try {
      command.apply(text);
      onClose();
    } catch (e) {
      setError((e as Error).message);
    }
  }
  async function create() {
    if (!needle || busy) return;
    setBusy(true);
    try {
      if ((await prepareLeave("mode")).some((r) => r.status === "needs-action"))
        throw Error("请先保存本机修改");
      const id = uid(),
        title = query.trim();
      await run({
        type: "note.create",
        recover: true,
        note: {
          id,
          title,
          body: "",
          section: note.section,
          folderId: note.folderId,
          revision: 1,
          favorite: false,
          pinned: false,
          tags: [],
          createdAt: new Date().toISOString(),
          updatedAt: new Date().toISOString(),
        },
      });
      apply(autoLink(resolveCreated(id), title));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <Modal
      title={command.kind === "block" ? "插入内容" : "引用笔记"}
      onClose={() => {
        if (!busy) onClose();
      }}
    >
      <ErrorMessage message={error} />
      {command.kind === "block" ? (
        blocks.map(([title, text]) => (
          <button key={title} className="file-row" onClick={() => apply(text)}>
            {title}
          </button>
        ))
      ) : (
        <>
          <input
            className="form-input"
            autoFocus
            placeholder="输入标题查找笔记"
            maxLength={512}
            value={query}
            disabled={busy}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => {
              if (
                e.key === "Enter" &&
                !e.nativeEvent.isComposing &&
                references.length
              ) {
                e.preventDefault();
                apply(autoLink(references[0].id, references[0].title));
              }
            }}
          />
          {references.map((n) => (
            <button
              key={n.id}
              className="file-row"
              onClick={() => apply(autoLink(n.id, n.title))}
            >
              {n.title}
              <small>
                {folderPath(data!.folders, n.folderId, n.section)} ·{" "}
                {n.updatedAt.slice(0, 10)}
              </small>
            </button>
          ))}
          {!references.length && needle && (
            <button
              disabled={busy}
              className="primary"
              onClick={() => void create()}
            >
              新建并引用“{query.trim()}”
            </button>
          )}
        </>
      )}
    </Modal>
  );
}

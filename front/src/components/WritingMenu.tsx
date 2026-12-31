import { useSubmission } from "../hooks/submission";
import { useState } from "react";
import { useLibrary } from "../data/context";
import { resolveCreated } from "../data/commands";
import { checkAccess, recoveryScope } from "../data/session";
import { prepareLeave } from "../data/pending-editor";
import { type Note, uid } from "../data/types";
import { folderPath, newNote } from "../lib/domain";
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
  const [access] = useState(recoveryScope);
  const [query, setQuery] = useState("");
  const { busy, error, setError, submit } = useSubmission({ clearOnStart: false });
  const needle = query.trim().toLocaleLowerCase();
  const references: Note[] = [];
  if (command.kind === "reference") {
    for (const n of data!.notes) {
      if (n.id === note.id || (needle && !n.title.toLocaleLowerCase().includes(needle))) continue;
      references.push(n);
      if (references.length === 30) break;
    }
  }
  function apply(text: string) {
    try {
      checkAccess(access);
      command.apply(text);
      onClose();
    } catch (e) {
      setError((e as Error).message);
    }
  }
  function create() {
    if (!needle || busy) return;
    return submit(async () => {
      if ((await prepareLeave("mode")).some((r) => r.status === "needs-action"))
        throw Error("请先保存本机修改");
      checkAccess(access);
      const id = uid(),
        title = query.trim();
      const target = newNote(id, note.section, note.folderId, { title });
      await run({ type: "note.create", recover: true, note: target });
      apply(autoLink(resolveCreated(target), title));
    });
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

import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { Modal } from "../components/Primitives";
import { useLibrary } from "../data/context";
import { api } from "../data/session";
import { ensureServerNote } from "../data/server";
import { writeRecoverable } from "../data/requests";
import { calendarLabel } from "./calendar";
import { message, scope, settleDay } from "./client";

export function useDiary(timeline?: { capture: boolean; current: string }) {
  const { notify, replace } = useLibrary();
  const navigate = useNavigate();
  const [opening, setOpening] = useState(false);
  const [confirmDay, ask] = useState("");

  async function open(key: string, create = false) {
    if (opening) return;
    setOpening(true);
    try {
      if (!create && timeline?.capture) await settleDay(key);
      const result = create
        ? await writeRecoverable("/day-records/" + key + "/open", scope(), key)
        : await api("/day-records/" + key);
      if (result.projection_state === "trashed") {
        navigate("/trash");
        return;
      }
      if (!result.note_id) {
        ask(key);
        return;
      }
      replace(await ensureServerNote(result.note_id, true));
      ask("");
      navigate("/notes/" + result.note_id);
    } catch (e) {
      notify(message(e));
    } finally {
      setOpening(false);
    }
  }

  const confirmation = confirmDay && (
    <Modal title="新建日记" onClose={() => ask("")}>
      <p>{timeline ? calendarLabel(confirmDay, timeline.current) : confirmDay} 还没有日记。</p>
      <div className="action-row">
        <button
          className="primary"
          disabled={opening}
          onClick={() => void open(confirmDay, true)}
        >
          创建并打开
        </button>
        <button
          className="secondary"
          disabled={timeline && opening}
          onClick={() => ask("")}
        >
          取消
        </button>
      </div>
    </Modal>
  );
  return { open, opening, confirmation };
}

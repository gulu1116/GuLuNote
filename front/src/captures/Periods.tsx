import { observeResult } from "../lib/observe";
import { useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { Modal } from "../components/Primitives";
import { useLibrary } from "../data/context";
import { api } from "../data/session";
import { ensureServerNote } from "../data/server";
import { writeRecoverable } from "../data/requests";
import { scope, message, type Proof, expected } from "./client";

type Period = Partial<Proof> & {
  label: string;
  start: string;
  end: string;
  note_id: string | null;
  title?: string;
  state: "new" | "missing" | "edited" | "current" | "intact" | "trashed";
  items: [string, string, string][];
};
const names = { week: "周记", month: "月记", quarter: "季记", year: "年记" };

export function PeriodButton({ day }: { day: string }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button className="secondary" onClick={() => setOpen(true)}>
        周期笔记
      </button>
      {open && <Periods initial={day} close={() => setOpen(false)} />}
    </>
  );
}
export function Periods({
  initial,
  close,
}: {
  initial: string;
  close: () => void;
}) {
  const [day, setDay] = useState(initial);
  const [kind, setKind] = useState("week");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [retry, refresh] = useState(0);
  const [info, update] = useState<Period>();
  const [confirm, setConfirm] = useState(false);
  const { replace } = useLibrary();
  const navigate = useNavigate();
  const url = "/periods/" + kind + "/" + day;
  useEffect(() => {
    update(undefined);
    setError("");
    setConfirm(false);
    if (!day) return;
    const controller = new AbortController();
    return observeResult(
      api<Period>(url, { signal: controller.signal }),
      update,
      (e) => setError(message(e)),
      { controller },
    );
  }, [url, retry]);
  async function apply(action: string) {
    if (!info || busy) return;
    setBusy(true);
    setError("");
    try {
      const id =
        action === "visit"
          ? info.note_id
          : (
              await writeRecoverable(
                url,
                {
                  ...(info.note_id ? expected(info as Proof) : scope()),
                  action,
                },
                day,
              )
            ).note_id;
      if (!id) {
        refresh((n) => n + 1);
        return;
      }
      replace(await ensureServerNote(id, true));
      close();
      navigate("/notes/" + id);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }
  function action(command: string, label: string, className = "secondary") {
    return (
      <button
        disabled={busy}
        className={className}
        onClick={() => void apply(command)}
      >
        {label}
      </button>
    );
  }
  return (
    <Modal title="周期笔记" onClose={close}>
      <div className="action-row">
        {Object.entries(names).map(([k, v]) => (
          <button
            key={k}
            aria-pressed={kind === k}
            disabled={busy}
            className={kind === k ? "primary" : "secondary"}
            onClick={() => setKind(k)}
          >
            {v}
          </button>
        ))}
        <input
          type="date"
          aria-label="周期内的日期"
          value={day}
          disabled={busy}
          onChange={(e) => setDay(e.target.value)}
        />
      </div>
      {error && (
        <p role="alert">
          {error}{" "}
          <button className="text-button" onClick={() => refresh((n) => n + 1)}>
            重新读取
          </button>
        </p>
      )}
      {!info && !error && <p role="status">{day ? "读取中…" : "请选择日期"}</p>}
      {info && (
        <>
          <h3>{info.title || info.label}</h3>
          <p>
            {info.start} 至 {info.end} · {info.items.length} 条记录
          </p>
          {info.items.length > 0 && (
            <details>
              <summary>查看本期汇总</summary>
              <ul>
                {info.items.map(([kind, id, text]) => (
                  <li key={kind + id}>
                    {kind} · {text}
                  </li>
                ))}
              </ul>
            </details>
          )}
          {info.state === "trashed" && (
            <p>
              已在回收站。<Link to="/trash">前往恢复</Link>
            </p>
          )}
          {info.state === "edited" && <p>汇总区有手动编辑，已保留原文。</p>}
          {info.state === "missing" && <p>当前没有汇总块，可在文末插入。</p>}
          {info.state === "intact" && <p>本期记录有变化，刷新只替换汇总区。</p>}
          <div className="action-row">
            {info.state !== "trashed" &&
              (info.note_id
                ? action("visit", "打开笔记", "primary")
                : action("open", "创建并汇总", "primary"))}
            {info.state === "new" && action("blank", "创建空白笔记")}
            {info.state === "intact" && action("refresh", "刷新汇总")}
            {info.state === "missing" && action("insert", "插入汇总")}
            {info.note_id && (
              <button
                disabled={busy}
                className="text-button"
                onClick={() => setConfirm(!confirm)}
              >
                {confirm ? "取消" : "解除绑定"}
              </button>
            )}
          </div>
          {confirm && (
            <p>
              仅解除周期关联，原笔记会保留。{" "}
              {action("unbind", "确认解除")}
            </p>
          )}
        </>
      )}
    </Modal>
  );
}

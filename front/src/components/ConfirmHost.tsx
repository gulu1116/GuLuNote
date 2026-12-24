import { useEffect, useRef, useState } from "react";
import { registerConfirm, type ConfirmRequest } from "../lib/confirm";
import { Modal } from "./Primitives";

type Pending = ConfirmRequest & { id: number; resolve: (ok: boolean) => void };

// 同一时间只显示一个确认框，后续请求按顺序排队。
export function ConfirmHost() {
  const queue = useRef<Pending[]>([]);
  const counter = useRef(0);
  const [current, show] = useState<Pending | null>(null);
  useEffect(() => {
    const release = registerConfirm(
      (request) =>
        new Promise<boolean>((resolve) => {
          queue.current.push({ ...request, id: ++counter.current, resolve });
          if (queue.current.length === 1) show(queue.current[0]);
        }),
    );
    return () => {
      release();
      for (const item of queue.current.splice(0)) item.resolve(false);
    };
  }, []);
  if (!current) return null;
  const settle = (ok: boolean) => {
    const done = queue.current.shift();
    done?.resolve(ok);
    show(queue.current[0] || null);
  };
  return (
    <Modal
      key={current.id}
      compact
      title={current.title}
      onClose={() => settle(false)}
      footer={
        <>
          <span />
          <div>
            <button
              className="secondary"
              data-autofocus={current.danger || undefined}
              onClick={() => settle(false)}
            >
              {current.cancel || "取消"}
            </button>
            <button
              className={current.danger ? "danger-button" : "primary"}
              data-autofocus={!current.danger || undefined}
              onClick={() => settle(true)}
            >
              {current.confirm}
            </button>
          </div>
        </>
      }
    >
      <div className="confirm-body">
        <p>{current.message}</p>
        {!!current.detail?.length && (
          <ul>
            {current.detail.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
        )}
      </div>
    </Modal>
  );
}

import { formSubmit } from "./options";
import { useEffect, useRef, useState } from "react";
import {
  registerConfirm,
  type ConfirmRequest,
  type TextRequest,
} from "../lib/confirm";
import { Modal } from "./Primitives";

type Pending = (ConfirmRequest | TextRequest) & {
  id: number;
  resolve: (result: boolean | string) => void;
};

// 同一时间只显示一个确认框，后续请求按顺序排队。
export function ConfirmHost() {
  const queue = useRef<Pending[]>([]);
  const counter = useRef(0);
  const [current, show] = useState<Pending | null>(null);
  useEffect(() => {
    const release = registerConfirm(
      (request) =>
        new Promise<boolean | string>((resolve) => {
          queue.current.push({ ...request, id: ++counter.current, resolve });
          if (queue.current.length === 1) show(queue.current[0]);
        }),
    );
    const cancel = () => {
      for (const item of queue.current.splice(0)) item.resolve(false);
      show(null);
    };
    window.addEventListener("popstate", cancel);
    return () => {
      release();
      window.removeEventListener("popstate", cancel);
      cancel();
    };
  }, []);
  if (!current) return null;
  const input = "input" in current ? current.input : undefined;
  const formId = "confirm-" + current.id;
  const settle = (ok: boolean | string) => {
    if (current !== queue.current[0]) return;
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
              type={input ? "submit" : "button"}
              form={input ? formId : undefined}
              className={current.danger ? "danger-button" : "primary"}
              data-autofocus={!current.danger || undefined}
              onClick={input ? undefined : () => settle(true)}
            >
              {current.confirm}
            </button>
          </div>
        </>
      }
    >
      <div className="confirm-body">
        <p>{current.message}</p>
        {input && (
          <form
            id={formId}
            onSubmit={formSubmit((e) => {
              const value = String(
                new FormData(e.currentTarget).get("value"),
              ).trim();
              if (value || input.optional) settle(value);
            })}
          >
            <label>
              {input.label}
              <input
                name="value"
                className="form-input"
                data-autofocus
                maxLength={input.maxLength}
                required={!input.optional}
                pattern={input.optional ? undefined : ".*\\S.*"}
              />
            </label>
          </form>
        )}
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

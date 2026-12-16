import { useState, useRef } from "react";
import { createPortal } from "react-dom";
import type { Note, Task, Properties } from "../data/types";
import { Modal, ErrorMessage } from "./Primitives";

type Values = Properties & Pick<Note, "note_type">;
const names = { note_type: "类型", remark: "备注", next_step: "下一步" };
const types = new Map(
  Object.entries({
    Log: "记录",
    Ask: "问题",
    Exp: "经验",
    How: "方法",
    Idea: "灵感",
    Ref: "资料",
  }),
);
const keys = Object.keys(names) as (keyof Values)[];

export function propertyKey(key: string, composing: boolean, shift = false) {
  if (composing || shift) return;
  if (key === "Escape") return "discard";
  if (key === "Enter") return "save";
  if (key === "ArrowDown") return 1;
  if (key === "ArrowUp") return -1;
}
export function propertyError(key: keyof Values, value?: string | null) {
  const max = key === "remark" ? 4096 : 512;
  return value && Array.from(value).length > max
    ? names[key] + "最多 " + max + " 字"
    : "";
}

export function PropertiesPanel<T extends Note | Task>({
  row,
  current = row,
  reselect,
  save,
  disabled,
}: {
  row: T;
  current?: T | null;
  reselect?: (row: T) => void;
  save: (original: T, patch: Values) => Promise<void>;
  disabled?: boolean;
}) {
  const [base, setBase] = useState<T>();
  const [patch, setPatch] = useState<Values>({});
  const [adding, setAdding] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const composing = useRef(false);
  const original: Values = base ?? {};
  const selected = { ...original, ...patch };
  const previous = original.note_type;
  const stale =
    base &&
    (!current ||
      base.revision !== current.revision ||
      ("body" in base && "body" in current
        ? base.origin?.edit_token !== current.origin?.edit_token
        : (base as Task).editToken !== (current as Task).editToken));
  const invalid = keys.some((k) => propertyError(k, patch[k]));
  const canSave =
    !busy && !invalid && !stale && !disabled && Object.keys(patch).length > 0;
  function change(key: keyof Values, value: string | null) {
    const next = { ...patch, [key]: value };
    if (original[key] === value) delete next[key];
    setPatch(next);
  }
  async function submit() {
    if (!canSave || !base || composing.current) return;
    setBusy(true);
    try {
      await save(base, patch);
      setBase(undefined);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  const close = () => {
    if (!busy && !composing.current) setBase(undefined);
  };
  return (
    <>
      {"note_type" in row && row.note_type && (
        <span> · {types.get(row.note_type) ?? "待映射 " + row.note_type} </span>
      )}
      <button
        type="button"
        className="secondary"
        disabled={disabled}
        aria-expanded={!!base}
        onClick={() => {
          setBase(row);
          setPatch({});
          setAdding(false);
          setError("");
          composing.current = false;
        }}
      >
        属性
      </button>
      {base &&
        createPortal(
          <Modal
            title="属性"
            onClose={close}
            footer={
              <button className="primary" disabled={!canSave} onClick={submit}>
                保存属性
              </button>
            }
          >
            <ErrorMessage message={error} />
            {stale && (
              <div role="alert">
                {!current ? (
                  "当前版本不可读取，已保留本机输入。请核对权限并重新打开。"
                ) : (
                  <>
                    版本已变，原 r{base.revision}，当前 r{current.revision}
                    。核对后请重新选择。
                    {keys
                      .filter((k) => k !== "note_type" || "body" in base)
                      .map((k) => (
                        <div key={k}>
                          <p style={{ whiteSpace: "pre-wrap" }}>
                            {names[k]} · 原值 {original[k] ?? "未设置"} · 当前{" "}
                            {(current as Values)[k] ?? "未设置"}
                          </p>
                          {reselect &&
                            Object.hasOwn(patch, k) &&
                            patch[k] !== (current as Values)[k] && (
                              <button
                                type="button"
                                disabled={busy}
                                onClick={() => {
                                  if (composing.current) return;
                                  reselect(current);
                                  setBase(current);
                                  setPatch({ [k]: patch[k] });
                                  setAdding(true);
                                  setError("");
                                }}
                              >
                                仅重选本机{names[k]}，放弃其余修改后核对
                              </button>
                            )}
                        </div>
                      ))}
                  </>
                )}
              </div>
            )}
            <fieldset
              style={{ border: 0, padding: 0 }}
              disabled={busy}
              onCompositionStart={() => (composing.current = true)}
              onCompositionEnd={() => (composing.current = false)}
              onKeyDown={(e) => {
                const action = propertyKey(
                  e.key,
                  composing.current ||
                    e.nativeEvent.isComposing ||
                    e.keyCode === 229,
                  e.shiftKey,
                );
                if (
                  !action ||
                  (e.target instanceof HTMLButtonElement && action === "save")
                )
                  return;
                if (
                  e.target instanceof HTMLSelectElement &&
                  typeof action === "number" &&
                  !e.altKey
                )
                  return;
                e.preventDefault();
                e.stopPropagation();
                if (action === "discard") close();
                else if (action === "save") void submit();
                else {
                  const items = Array.from(
                    e.currentTarget.querySelectorAll<HTMLElement>(
                      "[data-property]",
                    ),
                  );
                  items[
                    (items.indexOf(e.target as HTMLElement) +
                      action +
                      items.length) %
                      items.length
                  ]?.focus();
                }
              }}
            >
              {keys
                .filter((k) => k !== "note_type" || "body" in base)
                .map((k) => {
                  if (!adding && original[k] == null) return null;
                  const message = propertyError(k, patch[k]);
                  const Input = k === "remark" ? "textarea" : "input";
                  return (
                    <div key={k}>
                      <label>
                        {names[k]}
                        {k === "note_type" ? (
                          <select
                            data-property
                            className="form-input"
                            value={selected[k] ?? ""}
                            onChange={(e) => change(k, e.target.value || null)}
                          >
                            <option value="">未设置</option>
                            {previous && !types.has(previous) && (
                              <option disabled value={previous}>
                                待映射 {previous}
                              </option>
                            )}
                            {[...types].map(([id, label]) => (
                              <option key={id} value={id}>
                                {label}
                              </option>
                            ))}
                          </select>
                        ) : (
                          <Input
                            data-property
                            className="form-input"
                            placeholder={
                              k === "remark" ? "Shift + Enter 换行" : "可选"
                            }
                            aria-invalid={!!message}
                            value={selected[k] ?? ""}
                            onChange={(e) => change(k, e.target.value)}
                          />
                        )}
                      </label>
                      {message && <span role="alert">{message}</span>}
                      <button type="button" onClick={() => change(k, null)}>
                        清空{names[k]}
                      </button>
                    </div>
                  );
                })}
              {!adding &&
                keys.some(
                  (k) =>
                    (k !== "note_type" || "body" in base) &&
                    original[k] == null,
                ) && (
                  <button
                    data-property
                    className="secondary"
                    onClick={() => setAdding(true)}
                  >
                    添加属性
                  </button>
                )}
            </fieldset>
          </Modal>,
          document.body,
        )}
    </>
  );
}

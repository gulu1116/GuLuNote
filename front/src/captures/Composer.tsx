import { findNote } from "../lib/domain";
import { textButton } from "../components/buttons";
import { checkbox } from "../components/options";
import { codePointLength } from "../lib/unicode";
import { isComposing } from "../lib/keyboard";
import { confirmDanger } from "../lib/confirm";
import { asChecklist } from "./checklist";
import { useEffect, useRef, useState } from "react";
import { Icon, Modal } from "../components/Primitives";
import { uid } from "../data/types";
import { useLibrary } from "../data/context";
import { libraryScope } from "../data/session";
import { scopeKey } from "../data/operations";
import { isNetworkError } from "../lib/network-errors";
import { copyText } from "../lib/clipboard";
import {
  draft,
  finishDraft,
  freeze,
  pending,
  removePendingFile,
  saveDraft,
  send,
  type Input,
  type Pending,
} from "../data/capture-store";
import { CAPTURE_LIMIT, flags, message } from "./client";

const defaults = {
  combo: false,
  focus: false,
  timestamps: true,
  lock: true,
  continue: true,
  highlight: true,
  confirmTrash: false,
  hotkey: "J",
};
export const preferences = (scope = libraryScope()): typeof defaults => {
  try {
    return {
      ...defaults,
      ...JSON.parse(localStorage.getItem("captures." + scope) || "{}"),
    };
  } catch {
    return defaults;
  }
};
const options = {
  combo: "Ctrl / ⌘ + Enter 记录",
  focus: "打开速记页时聚焦",
  confirmTrash: "移入回收站前确认",
  timestamps: "时间戳增强",
  lock: "锁定原时间标记",
  continue: "条目末尾回车续写时间",
  highlight: "阅读时突出时间",
};
// 以资料库的连接恢复为准。局域网服务重启时浏览器未必会触发 online。
// 放在应用外壳上，让切换页面或关闭速记弹窗后的待发记录也能继续同步。
export function useCaptureSync() {
  const { data, disconnected, notify } = useLibrary();
  const key =
    data && flags().capture_enabled && !disconnected ? libraryScope() : "";
  useEffect(() => {
    if (!key) return;
    let active = true;
    const resume = async () => {
      try {
        for (const row of await pending()) {
          if (!active) return;
          try {
            await send(row);
          } catch (error) {
            if (isNetworkError(error)) return;
            if (active) notify("有速记仅存本机，请在速记页核对");
          }
        }
      } catch (error) {
        if (active) notify(message(error));
      }
    };
    void resume();
    window.addEventListener("online", resume);
    return () => {
      active = false;
      window.removeEventListener("online", resume);
    };
  }, [key, notify]);
}

type ComposerProps = { sourceId?: string; modal?: boolean };

export function Composer(props: ComposerProps) {
  const context = useLibrary();
  const owner = context.data?.taskScope;
  const scope = owner ? scopeKey(owner) : libraryScope();
  const slot = scope + "." + (props.sourceId || "quick");
  // Text, files and late completions belong to one draft, even on same-route Back.
  return (
    <CaptureDraft key={slot} {...props} context={context} scope={scope} slot={slot} />
  );
}

function CaptureDraft({
  sourceId,
  modal = false,
  context: { data, disconnected },
  scope,
  slot: key,
}: ComposerProps & {
  context: ReturnType<typeof useLibrary>;
  scope: string;
  slot: string;
}) {
  const zone = data?.preferences.timezone;
  const field = useRef<HTMLTextAreaElement>(null);
  const [input, setInput] = useState<Input>({
    markdown: "",
    files: [],
    source: sourceId,
  });
  const [ready, setReady] = useState(false);
  const [prefs, setPrefs] = useState(() => preferences(scope));
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [rows, setRows] = useState<Pending[]>([]);
  const [alone, setAlone] = useState(false);
  const [optionsOpen, showOptions] = useState(false);
  const [issue, setIssue] = useState("");
  const composing = useRef(false);
  const active = useRef(false);
  const count = codePointLength(input.markdown);
  const tooLong = count > CAPTURE_LIMIT;
  const invalid =
    !ready ||
    busy ||
    (!input.markdown.trim() && !input.files.length) ||
    tooLong;
  function change(next: Input) {
    const saved = { ...next, draftVersion: uid() };
    setInput(saved);
    void saveDraft(key, saved, input).catch(() =>
      setIssue("本机保存失败，请先复制输入"),
    );
  }
  function files(list: FileList | null) {
    if (list?.length)
      change({ ...input, files: [...input.files, ...Array.from(list)] });
  }
  async function sync(row: Pending) {
    try {
      const result = await send(row);
      setNotice(
        result.projection_state === "attached"
          ? "已记录到 " + result.day_key
          : row.timeline_only || !flags().period_enabled
            ? "已记录到时间线，未写日记"
            : "记录已保存，日记待写入",
      );
      setIssue("");
    } catch (error) {
      setIssue(isNetworkError(error) ? "" : "仅存本机 · " + message(error));
    }
  }
  useEffect(() => {
    let valid = true;
    draft(key)
      .then((d) => {
        if (!valid) return;
        if (d) setInput(d);
        setReady(true);
        if (modal || (!d && prefs.focus && !location.search && !location.hash))
          requestAnimationFrame(() => field.current?.focus());
      })
      .catch(() => setIssue("无法读取本机草稿，请检查存储权限"));
    const refresh = () =>
      pending()
        .then((items) => {
          if (valid) setRows(items);
        })
        .catch((e) => setIssue(message(e)));
    void refresh();
    window.addEventListener("gulunote:captures", refresh);
    return () => {
      valid = false;
      window.removeEventListener("gulunote:captures", refresh);
    };
  }, [key]);
  async function submit() {
    if (invalid || active.current || composing.current) return;
    active.current = true;
    setBusy(true);
    try {
      if (!zone) throw Error("缺少库时区，输入已保留");
      if (scope !== libraryScope()) throw Error("请先连接笔记库");
      const row = freeze(input, zone, alone || !flags().period_enabled);
      await finishDraft(key, input, row);
      setInput({ markdown: "", files: [], source: sourceId });
      setNotice("");
      setIssue("");
      if (!disconnected) void sync(row);
    } catch (e) {
      setIssue(message(e));
    } finally {
      active.current = false;
      setBusy(false);
      requestAnimationFrame(() => field.current?.focus());
    }
  }
  function prefer(next: typeof defaults) {
    localStorage.setItem("captures." + scope, JSON.stringify(next));
    setPrefs(next);
  }
  function insert() {
    const area = field.current;
    if (!area) return;
    const result = asChecklist(
      input.markdown,
      area.selectionStart,
      area.selectionEnd,
    );
    change({ ...input, markdown: result.text });
    requestAnimationFrame(() => {
      area.focus();
      area.setSelectionRange(result.start, result.end);
    });
  }
  return (
    <div className="capture-compose">
      {input.source && (
        <button
          className="text-button"
          onClick={() => change({ ...input, source: undefined })}
        >
          来源 ·{" "}
          {findNote(data?.notes, input.source)?.title || "当前笔记"}{" "}
          ×
        </button>
      )}
      <textarea
        aria-label="速记内容"
        data-autofocus=""
        ref={field}
        disabled={!ready || busy}
        rows={3}
        placeholder="写下此刻的想法，或粘贴图片…"
        value={input.markdown}
        onCompositionStart={() => {
          composing.current = true;
        }}
        onCompositionEnd={() => {
          composing.current = false;
        }}
        onChange={(e) => change({ ...input, markdown: e.target.value })}
        onPaste={(e) => {
          if (e.clipboardData.files.length) {
            e.preventDefault();
            files(e.clipboardData.files);
          }
        }}
        onKeyDown={(e) => {
          if (isComposing(e) || composing.current) return;
          if (
            flags().inline_todos_enabled &&
            (e.ctrlKey || e.metaKey) &&
            !e.altKey &&
            ((!e.shiftKey && e.key.toLowerCase() === "l") ||
              (e.shiftKey && e.code === "Digit9"))
          ) {
            e.preventDefault();
            insert();
            return;
          }
          if (
            e.key !== "Enter" ||
            e.shiftKey ||
            matchMedia("(pointer:coarse)").matches
          )
            return;
          if ((e.metaKey || e.ctrlKey) !== prefs.combo) return;
          e.preventDefault();
          void submit();
        }}
      />
      {input.files.map((file, i) => (
        <button
          className="text-button"
          key={i}
          onClick={() =>
            change({ ...input, files: input.files.filter((_, j) => i !== j) })
          }
        >
          {file.name} ×
        </button>
      ))}
      <div className="capture-tools">
        <label className="capture-file" title="添加附件">
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d="M20 12 11 21a6 6 0 0 1-8-9l10-10a4 4 0 1 1 6 6L9 18a2 2 0 0 1-3-3l9-9" />
          </svg>
          <input
            type="file"
            aria-label="添加附件"
            disabled={!ready || busy}
            multiple
            onChange={(e) => {
              files(e.target.files);
              e.target.value = "";
            }}
          />
        </label>
        {flags().inline_todos_enabled && (
          <button
            className="icon-btn"
            title="插入待办，可选中多行（Ctrl / ⌘ + Shift + 9）"
            aria-keyshortcuts="Control+Shift+9 Meta+Shift+9"
            aria-label="插入待办"
            disabled={!ready || busy}
            onClick={insert}
          >
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <rect x="3" y="3" width="18" height="18" rx="4" />
              <path d="M7 12l3 3 7-7" />
            </svg>
          </button>
        )}
        <button
          className="icon-btn"
          aria-label="记录偏好"
          title="记录偏好"
          onClick={() => showOptions(true)}
        >
          <Icon name="settings" />
        </button>
        {alone && flags().period_enabled && <small>只存时间线</small>}
        {count > 18000 ? (
          <small className={tooLong ? "capture-alert" : ""}>
            {count.toLocaleString()} / 20,000
            {tooLong ? " · 请拆分记录" : ""}
          </small>
        ) : (
          <small className="capture-key">
            {prefs.combo
              ? "Ctrl / ⌘ + Enter 记录"
              : "Enter 记录 · Shift + Enter 换行"}
          </small>
        )}
        <button
          className="primary"
          title={
            prefs.combo
              ? "Ctrl / ⌘ + Enter 记录"
              : "Enter 记录，Shift + Enter 换行"
          }
          disabled={invalid}
          onClick={submit}
        >
          记录
        </button>
      </div>
      {optionsOpen && (
        <Modal title="记录偏好" onClose={() => showOptions(false)}>
          <div className="capture-options">
            {flags().period_enabled && (
              <label>
                {checkbox(alone, setAlone)}
                只存时间线
              </label>
            )}
            {(Object.keys(options) as (keyof typeof options)[]).map((k) => (
              <label key={k}>
                {checkbox(
                  prefs[k],
                  (on) => prefer({ ...prefs, [k]: on }),
                  ["lock", "continue", "highlight"].includes(k) && !prefs.timestamps,
                )}
                {options[k]}
              </label>
            ))}
            <label>
              快速打开 · Alt + Shift +{" "}
              <input
                size={1}
                maxLength={1}
                value={prefs.hotkey}
                onChange={(e) =>
                  prefer({ ...prefs, hotkey: e.target.value.toUpperCase() })
                }
              />
            </label>
          </div>
        </Modal>
      )}
      {(issue || notice) && (
        <small role="status" className={issue ? "capture-alert" : undefined}>
          {issue || notice}
        </small>
      )}
      {!!rows.length && (
        <details open>
          <summary>仅存本机 · {rows.length} 条待发送</summary>
          {rows.map((row) => (
            <div key={row.capture_id} className="capture-pending">
              {row.day_key} · {row.markdown.slice(0, 120)}{" "}
              {row.files.map((f) => (
                <span key={f.create}>
                  <FileLink file={f.file} />
                  <button
                    className="text-button"
                    aria-label={"移除 " + f.file.name}
                    onClick={async () => {
                      if (
                        await confirmDanger(
                          "移除附件",
                          "取消上传并移除「" + f.file.name + "」？",
                        )
                      )
                        void removePendingFile(row, f)
                          .then(() => {
                            setIssue("");
                            setNotice("已移除附件，可重试同步剩余内容");
                          })
                          .catch((e) => setIssue(message(e)));
                    }}
                  >
                    移除
                  </button>
                </span>
              ))}
              {textButton("重试同步", () => void sync(row))}
              {textButton("复制原文", () => void copyText(row.markdown))}
            </div>
          ))}
        </details>
      )}
    </div>
  );
}
function FileLink({ file }: { file: File }) {
  const [url, setUrl] = useState("");
  useEffect(() => {
    const value = URL.createObjectURL(file);
    setUrl(value);
    return () => URL.revokeObjectURL(value);
  }, [file]);
  return (
    <a download={file.name} href={url}>
      {file.name} · 待上传
    </a>
  );
}
export function CaptureButton({ sourceId }: { sourceId?: string }) {
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    function shortcut(e: KeyboardEvent) {
      if (
        !flags().capture_enabled ||
        e.isComposing ||
        !e.altKey ||
        !e.shiftKey ||
        e.key.toUpperCase() !== preferences().hotkey ||
        document.querySelector("dialog[open]")
      )
        return;
      if (!trigger.current?.getClientRects().length || e.defaultPrevented)
        return;
      e.preventDefault();
      setOpen(true);
    }
    window.addEventListener("keydown", shortcut);
    return () => window.removeEventListener("keydown", shortcut);
  }, []);
  if (!flags().capture_enabled) return null;
  return (
    <>
      <button
        ref={trigger}
        className="text-button"
        onClick={() => setOpen(true)}
      >
        <Icon name="edit" />
        速记
      </button>
      {open && (
        <Modal title="快速记录" onClose={() => setOpen(false)}>
          <Composer sourceId={sourceId} modal />
          {textButton("独立小窗", () => {
            const popup = window.open(
              "/captures?quick=1" + (sourceId ? "&source=" + sourceId : ""),
              "gulunote-capture",
              "popup,width=480,height=680",
            );
            if (popup) setOpen(false);
          })}
        </Modal>
      )}
    </>
  );
}

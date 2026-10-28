import {
  useEffect,
  useId,
  useRef,
  type ReactNode,
  type FormEvent,
} from "react";
import { ResizeHandle, usePanelWidth, useAvailableWidth } from "./ResizeHandle";
import icons from "../lib/icons.json";
const paths: Record<string, string> = {
  book: "M4 4h6l2 2 2-2h6v15h-6l-2 2-2-2H4z M12 6v15",
  home: "M3 11l9-8 9 8 M5 10v10h14V10 M10 20v-6h4v6",
  folder: "M3 6h7l2 3h9v11H3z",
  settings:
    "M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8 M9 3h6l1 3 3 1 2 5-2 5-3 1-1 3H9l-1-3-3-1-2-5 2-5 3-1z",
  search: "M10 3a7 7 0 1 0 0 14 7 7 0 0 0 0-14 M15 15l6 6",
  plus: "M12 5v14 M5 12h14",
  arrow: "M4 12h15 M14 7l5 5-5 5",
  pin: "M9 3h6 M10 3v6l-4 5h12l-4-5V3 M12 14v7",
  close: "M6 6l12 12 M18 6L6 18",
  check: "M5 12l4 4L19 6",
  menu: "M4 6h16 M4 12h16 M4 18h16",
};
export function Icon({ name }: { name: string }) {
  const source = (icons as Record<string, string>)[name];
  if (source)
    return (
      <span
        className="svg-icon"
        aria-hidden="true"
        dangerouslySetInnerHTML={{ __html: source }}
      />
    );
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d={paths[name] || paths.book} />
    </svg>
  );
}
export function MountainMoon() {
  return (
    <svg
      className="mountain-moon"
      viewBox="0 0 340 230"
      fill="none"
      aria-hidden="true"
    >
      <circle cx="212" cy="70" r="35" fill="currentColor" opacity=".06" />
      <path
        d="M15 175 Q70 83 132 157 Q196 75 263 160 Q308 119 340 161 L340 210 L15 210Z"
        fill="currentColor"
        opacity=".035"
      />
      <path
        d="M0 187 C68 188 77 122 127 137 S196 211 244 156 S293 138 340 166"
        stroke="currentColor"
        strokeWidth="1"
        opacity=".26"
      />
      <path
        d="M30 200 C84 194 95 162 151 176 S232 187 277 171 S311 178 340 178"
        stroke="currentColor"
        opacity=".18"
      />
      <path
        d="M87 194 Q112 201 143 197 M166 202 Q203 207 249 198"
        stroke="currentColor"
        opacity=".2"
      />
      <path d="M180 75q6-6 12 0q7-5 14 0" stroke="currentColor" opacity=".4" />
    </svg>
  );
}
export const Calligraphy = () => (
  <>
    <span className="title-fallback" aria-hidden="true">
      风月不言说
    </span>
    <span className="title-art" aria-hidden="true" />
  </>
);
export function PageHead({
  kicker,
  title,
  description,
  action,
}: {
  kicker: string;
  title: ReactNode;
  description?: ReactNode;
  action?: ReactNode;
}) {
  return (
    <div className="page-head">
      <div>
        <span className="page-kicker">{kicker}</span>
        <h1>{title}</h1>
        <p>{description}</p>
      </div>
      {action}
    </div>
  );
}
export function Empty({
  children,
  action,
}: {
  children: ReactNode;
  action?: ReactNode;
}) {
  return (
    <div className="empty">
      {children}
      {action && <div className="empty-action">{action}</div>}
    </div>
  );
}
export function ErrorMessage({
  message,
  retry,
}: {
  message: string;
  retry?: () => void;
}) {
  return message ? (
    <div className="error-message" role="alert">
      {message}
      {retry && (
        <button className="text-button" onClick={retry}>
          重试
        </button>
      )}
    </div>
  ) : null;
}
export function Modal({
  title,
  children,
  onClose,
  footer,
  wide = false,
  side = false,
  confirmDiscard = false,
}: {
  title: string;
  children: ReactNode;
  onClose: () => void;
  footer?: ReactNode;
  wide?: boolean;
  side?: boolean;
  confirmDiscard?: boolean;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const id = useId();
  const viewport = useAvailableWidth("body");
  const [width, setWidth] = usePanelWidth(
    `panel.${title}`,
    480,
    Math.min(320, viewport - 16),
    Math.min(960, viewport - 16),
  );
  const dirty = useRef(false);
  const close = () => {
    if (
      !confirmDiscard ||
      !dirty.current ||
      window.confirm("放弃尚未保存的更改？")
    )
      onClose();
  };
  const closeRef = useRef(onClose);
  closeRef.current = close;
  useEffect(() => {
    const d = ref.current!;
    const active = document.activeElement as HTMLElement | null;
    d.showModal();
    const input = d.querySelector<HTMLElement>(
      "[data-autofocus], input:not([type=hidden]):not(:disabled), textarea:not(:disabled)",
    );
    input?.focus();
    const cancel = (e: Event) => {
      e.preventDefault();
      closeRef.current();
    };
    d.addEventListener("cancel", cancel);
    const key = (e: KeyboardEvent) => {
      if (e.key !== "Tab") return;
      const list = Array.from(
        d.querySelectorAll<HTMLElement>(
          'button:not(:disabled),input:not(:disabled),textarea:not(:disabled),select:not(:disabled),a[href],[tabindex="0"]',
        ),
      ).filter((x) => x.getClientRects().length);
      const first = list[0],
        last = list.at(-1);
      if (e.shiftKey && document.activeElement === first) {
        e.preventDefault();
        last?.focus();
      } else if (!e.shiftKey && document.activeElement === last) {
        e.preventDefault();
        first?.focus();
      }
    };
    d.addEventListener("keydown", key);
    return () => {
      d.removeEventListener("cancel", cancel);
      d.removeEventListener("keydown", key);
      d.close();
      if (active?.isConnected) active.focus();
    };
  }, []);
  return (
    <dialog
      ref={ref}
      className={
        wide
          ? "appearance-dialog"
          : `detail-dialog ${side ? "panel-dialog" : ""}`
      }
      style={side ? { width } : undefined}
      onInputCapture={() => {
        dirty.current = true;
      }}
      onChangeCapture={() => {
        dirty.current = true;
      }}
      aria-labelledby={id}
    >
      {side && (
        <ResizeHandle
          label={`调整${title}面板宽度`}
          value={width}
          onChange={setWidth}
          min={320}
          max={960}
          reverse
          reset={480}
        />
      )}
      <div className="dialog-head">
        <h2 id={id}>{title}</h2>
        <button
          className="icon-btn"
          onClick={() => closeRef.current()}
          aria-label={`关闭${title}`}
        >
          <Icon name="close" />
        </button>
      </div>
      {wide ? children : <div className="detail-body">{children}</div>}
      <div className="dialog-foot">
        {footer || (
          <>
            <span />
            <button className="secondary" onClick={() => closeRef.current()}>
              关闭
            </button>
          </>
        )}
      </div>
    </dialog>
  );
}
export function Form({
  children,
  onSubmit,
}: {
  children: ReactNode;
  onSubmit: () => void;
}) {
  return (
    <form
      onSubmit={(e: FormEvent) => {
        e.preventDefault();
        onSubmit();
      }}
    >
      {children}
    </form>
  );
}

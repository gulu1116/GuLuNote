import {
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
  type FormEvent,
} from "react";
import { createPortal } from "react-dom";
import { ResizeHandle, usePanelWidth, useAvailableWidth } from "./ResizeHandle";

const paths: Record<string, string> = {
  timer:
    "M5 13a8 8 0 1 0 16 0 8 8 0 1 0-16 0 M10 2h6 M13 5V2 M13 13l3-4 M19 7l2-2",
  journal: "M5 3h15v18H5z M3 7h4 M3 12h4 M3 17h4 M10 8h6 M10 12h4",
  activity: "M2 12h5l3-8 4 16 3-8h5",
  layers: "M2 7l10-5 10 5-10 5z M2 12l10 5 10-5 M2 17l10 5 10-5",
  chart: "M3 3v18h18 M8 16v-4 M13 16V6 M18 16v-6",
  work: "M3 7h18v14H3z M8 7V3h8v4 M3 12h18 M10 12v3h4v-3",
  study: "M3 4h7l2 2 2-2h7v16h-7l-2 2-2-2H3z M12 6v16",
  life: "M3 11l9-8 9 8 M5 10v11h14V10 M10 21v-7h4v7",
  inbox: "M5 4h14l3 12v5H2v-5z M2 16h6l2 3h4l2-3h6",
  calendar: "M3 5h18v16H3z M7 3v4 M17 3v4 M3 10h18 M7 14h2 M13 14h2 M7 18h2",
  spark: "M12 3l3 6 6 3-6 3-3 6-3-6-6-3 6-3z",
  half: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18 M12 3v18",
  refresh:
    "M3 10a9 9 0 0 1 15-5l3 3 M21 3v5h-5 M21 14a9 9 0 0 1-15 5l-3-3 M3 21v-5h5",
  history: "M3 3v6h6 M3 9a9 9 0 1 1 0 6 M12 7v5l3 2",

  book: "M4 4h6l2 2 2-2h6v15h-6l-2 2-2-2H4z M12 6v15",
  home: "M3 11l9-8 9 8 M5 10v10h14V10 M10 20v-6h4v6",
  trash: "M4 6h16 M9 6V3h6v3 M6 6l1 15h10l1-15 M10 10v7 M14 10v7",
  archive: "M3 4h18v5H3z M5 9v11h14V9 M9 13h6",
  folder: "M3 6h7l2 3h9v11H3z",
  "folder-open": "M3 19V5h7l2 3h8v3M3 19l3-8h16l-3 8H3z",
  filter: "M4 6h16M7 12h10M10 18h4",
  settings:
    "M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8 M9 3h6l1 3 3 1 2 5-2 5-3 1-1 3H9l-1-3-3-1-2-5 2-5 3-1z",
  search: "M10 3a7 7 0 1 0 0 14 7 7 0 0 0 0-14 M15 15l6 6",
  minus: "M5 12h14",
  plus: "M12 5v14 M5 12h14",
  arrow: "M4 12h15 M14 7l5 5-5 5",
  up: "M12 20V4 M5 11l7-7 7 7",
  down: "M12 4v16 M5 13l7 7 7-7",
  sliders:
    "M3 7h6m4 0h8M3 17h10m4 0h4M9 7a2 2 0 1 0 4 0 2 2 0 1 0-4 0M13 17a2 2 0 1 0 4 0 2 2 0 1 0-4 0",
  "chevron-left": "M14 5l-7 7 7 7",
  "chevron-right": "M10 5l7 7-7 7",
  locate: "M12 3v4 M12 17v4 M3 12h4 M17 12h4 M8 8h8v8H8z",
  pin: "M9 3h6 M10 3v6l-4 5h12l-4-5V3 M12 14v7",
  close: "M6 6l12 12 M18 6L6 18",
  check: "M5 12l4 4L19 6",
  edit: "M15 4l5 5 M4 20l5-1L21 7l-5-5L4 14z",
  panel: "M3 4h18v16H3z M14 4v16 M17 8h1 M17 12h1",
  menu: "M4 6h16 M4 12h16 M4 18h16",
};
export function Icon({ name }: { name: string }) {
  if (name === "more")
    return (
      <svg viewBox="0 0 24 24" aria-hidden="true">
        {[5, 12, 19].map((x) => (
          <circle
            key={x}
            cx={x}
            cy="12"
            r="1.5"
            fill="currentColor"
            stroke="none"
          />
        ))}
      </svg>
    );
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d={paths[name] || paths.book} />
    </svg>
  );
}
export function AnchoredMenu({
  anchor,
  label,
  onClose,
  children,
  closeOnSelect = true,
}: {
  closeOnSelect?: boolean;
  anchor: HTMLElement;
  label: string;
  onClose: () => void;
  children: ReactNode;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const closeRef = useRef(onClose);
  closeRef.current = onClose;
  const [position, setPosition] = useState({ left: 0, top: 0 });
  useLayoutEffect(() => {
    const menu = ref.current!;
    const rect = anchor.getBoundingClientRect();
    setPosition({
      left: Math.max(
        8,
        Math.min(rect.left, window.innerWidth - menu.offsetWidth - 8),
      ),
      top: Math.max(
        8,
        Math.min(rect.bottom + 4, window.innerHeight - menu.offsetHeight - 8),
      ),
    });
    menu
      .querySelector<HTMLButtonElement>("button:not(:disabled)")
      ?.focus({ preventScroll: true });
    const outside = (event: PointerEvent) => {
      if (
        !menu.contains(event.target as Node) &&
        !anchor.contains(event.target as Node)
      )
        closeRef.current();
    };
    const moved = (event: Event) => {
      // A click can be delivered before the scroll that revealed the trigger.
      const current = anchor.getBoundingClientRect();
      if (
        event.type === "resize" ||
        !anchor.isConnected ||
        current.top !== rect.top ||
        current.left !== rect.left
      )
        closeRef.current();
    };
    document.addEventListener("pointerdown", outside);
    window.addEventListener("resize", moved);
    document.addEventListener("scroll", moved, true);
    return () => {
      document.removeEventListener("pointerdown", outside);
      window.removeEventListener("resize", moved);
      document.removeEventListener("scroll", moved, true);
      if (menu.contains(document.activeElement))
        anchor.focus({ preventScroll: true });
    };
  }, [anchor]);
  return createPortal(
    <div
      ref={ref}
      className="context-menu"
      role="menu"
      aria-label={label}
      style={position}
      onClick={(e) => {
        if (
          closeOnSelect &&
          (e.target as Element).closest("button:not(:disabled)")
        )
          onClose();
      }}
      onKeyDown={(e) => {
        if (e.key === "Escape" || e.key === "Tab") {
          if (e.key === "Escape") e.preventDefault();
          anchor.focus({ preventScroll: true });
          onClose();
        } else if (["ArrowDown", "ArrowUp", "Home", "End"].includes(e.key)) {
          e.preventDefault();
          const buttons = Array.from(
            ref.current!.querySelectorAll<HTMLButtonElement>(
              "button:not(:disabled)",
            ),
          );
          const index = buttons.indexOf(
            document.activeElement as HTMLButtonElement,
          );
          const next =
            e.key === "Home"
              ? 0
              : e.key === "End"
                ? buttons.length - 1
                : (index + (e.key === "ArrowDown" ? 1 : -1) + buttons.length) %
                  buttons.length;
          buttons[next]?.focus();
        }
      }}
    >
      {children}
    </div>,
    document.body,
  );
}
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
        {kicker && <span className="page-kicker">{kicker}</span>}
        <h1>{title}</h1>
        {description && <p>{description}</p>}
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
          'button:not(:disabled),input:not(:disabled),textarea:not(:disabled),select:not(:disabled),summary,a[href],[tabindex="0"]',
        ),
      ).filter(
        // Chromium 折叠 details 后仍可能保留内部表单的布局尺寸。
        (x) =>
          x.getClientRects().length &&
          !x.closest("details:not([open]) > :not(summary)"),
      );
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

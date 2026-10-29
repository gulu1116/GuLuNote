import { type ReactNode } from "react";
import { Icon } from "./Primitives";

export function Inspector({
  title,
  onClose,
  children,
}: {
  title: string;
  onClose: () => void;
  children: ReactNode;
}) {
  return (
    <aside className="note-inspector" aria-label={title}>
      <header className="inspector-head">
        <h2>{title}</h2>
        <button
          className="icon-btn"
          aria-label={`关闭${title}`}
          title="返回笔记"
          onClick={onClose}
        >
          <Icon name="close" />
        </button>
      </header>
      <div className="inspector-body">{children}</div>
    </aside>
  );
}

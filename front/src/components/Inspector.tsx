import { type ReactNode } from "react";
import { iconButton } from "./Primitives";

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
        {iconButton("close", `关闭${title}`, onClose, { title: "返回笔记" })}
      </header>
      <div className="inspector-body">{children}</div>
    </aside>
  );
}

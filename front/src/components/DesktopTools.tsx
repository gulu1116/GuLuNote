import { observeResult } from "../lib/observe";
import { useEffect, useState } from "react";
import { connect, write } from "../data/session";
import { BackupGuide } from "./BackupGuide";
import { ErrorMessage } from "./Primitives";

export function DesktopTools() {
  const [desktop, setDesktop] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    return observeResult(
      connect(),
      (b) => setDesktop(!!b.capabilities.desktop_management),
      (e) => setError(e.message),
    );
  }, []);
  if (!desktop) return <BackupGuide />;
  const open = (action: string) => {
    setError("");
    void write("/runtime/desktop-action", { action }).catch((e) =>
      setError(e.message),
    );
  };
  return (
    <div className="file-row">
      <h3>完整备份与恢复</h3>
      <p>备份前请确认笔记已保存。完整备份不包含浏览器未同步草稿或 AI 授权。</p>
      <button className="secondary" onClick={() => open("open_backup")}>
        创建完整备份
      </button>{" "}
      <button className="secondary" onClick={() => open("open_restore")}>
        选择备份并恢复
      </button>
      <ErrorMessage message={error} />
    </div>
  );
}

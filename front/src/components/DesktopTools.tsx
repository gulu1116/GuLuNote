import { useEffect, useState } from "react";
import { connect, write } from "../data/session";
import { BackupGuide } from "./BackupGuide";
import { ErrorMessage } from "./Primitives";

export function DesktopTools({ connection = false }: { connection?: boolean }) {
  const [desktop, setDesktop] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    void connect()
      .then((b) => {
        if (active) setDesktop(!!b.capabilities.desktop_management);
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, []);
  if (!desktop) return connection ? null : <BackupGuide />;
  const open = (action: string) => {
    setError("");
    void write("/runtime/desktop-action", { action }).catch((e) =>
      setError(e.message),
    );
  };
  return (
    <div className="file-row">
      <h3>{connection ? "本机连接设置" : "完整备份与恢复"}</h3>
      <p>
        {connection
          ? "在连接与访问中直接开启或关闭局域网访问。"
          : "备份前请确认笔记已保存。完整备份不包含浏览器未同步草稿或 AI 授权。"}
      </p>
      {connection ? (
        <button className="secondary" onClick={() => open("open_connection")}>
          配置局域网访问
        </button>
      ) : (
        <>
          <button className="secondary" onClick={() => open("open_backup")}>
            创建完整备份
          </button>{" "}
          <button className="secondary" onClick={() => open("open_restore")}>
            选择备份并恢复
          </button>
        </>
      )}
      <ErrorMessage message={error} />
    </div>
  );
}

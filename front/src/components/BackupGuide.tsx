import { copyText } from "../lib/clipboard";
import { useState } from "react";
export function BackupGuide() {
  const [copied, setCopied] = useState("");
  const filename =
    "gulunote-" +
    new Date().toISOString().slice(0, 19).replace(/[-:T]/g, "") +
    ".zip";
  const prefix = "docker compose --env-file .env -f deploy/compose.yaml";
  const backup = `${prefix} stop app\n${prefix} run --rm --no-deps app python -m app.supervisor.backup backup /data/backups/${filename}\n${prefix} up -d app`;
  const restore = `${prefix} stop app\n${prefix} run --rm --no-deps app python -m app.supervisor.backup restore /data/backups/替换成你的备份文件名.zip --replace-existing\n${prefix} up -d app`;
  const copy = async (text: string) => {
    try {
      await copyText(text);
      setCopied("命令已复制。请在项目目录逐条执行，上一条成功后再执行下一条。");
    } catch {
      setCopied("请手动选择并复制下面的命令。");
    }
  };
  return (
    <section className="backup-guide">
      <h3>完整备份与恢复（本机维护）</h3>
      <p>
        请先确认笔记已同步。在运行服务的电脑上，打开项目目录的终端，保持数据库运行，仅停止应用后执行备份。
      </p>
      <p>
        备份包含数据库记录、正式附件、任务和历史；不含浏览器未同步草稿、API Key
        或官方账号授权。恢复后需要重新连接 AI。
      </p>
      <details open>
        <summary>Docker Compose 备份步骤</summary>
        <pre>
          <code>{backup}</code>
        </pre>
        <button className="secondary" onClick={() => void copy(backup)}>
          复制备份命令
        </button>
        <p className="inline-note">
          备份保存在数据目录的 backups
          文件夹。建议另存到其他磁盘。命令失败时保留错误输出，不要继续执行恢复。
        </p>
      </details>
      <details>
        <summary>Docker Compose 恢复步骤</summary>
        <p>
          恢复会替换当前知识库。先另外备份当前数据，再将下面的文件名换成已有备份，逐条运行。
        </p>
        <p>
          从旧版升级时，请先按项目 README
          的“一次性升级”步骤授予恢复库权限。新安装会自动完成授权。
        </p>
        <pre>
          <code>{restore}</code>
        </pre>
        <button className="secondary" onClick={() => void copy(restore)}>
          复制恢复命令
        </button>
      </details>
      <details>
        <summary>手动安装方式</summary>
        <p>
          在项目目录启用 Python
          环境并加载自己的配置后执行。把备份路径换成数据目录下的真实绝对路径。
        </p>
        <pre>
          <code>
            {
              "bash scripts/stop.sh --mode native\npython -m app.supervisor.backup backup /你的数据目录/backups/笔记备份.zip\nbash scripts/start.sh --mode native"
            }
          </code>
        </pre>
        <p>
          恢复时使用{" "}
          <code>
            python -m app.supervisor.backup restore /备份文件完整路径
            --replace-existing
          </code>
          ；同样先停止服务并另备份当前数据。
        </p>
      </details>
      {copied && <p role="status">{copied}</p>}
    </section>
  );
}

import { useState } from "react";
import { api } from "../data/session";
import { downloadBlob } from "../lib/export";
import { Modal } from "./Primitives";

const types = {
  missing_assets: "缺失或大小不符的附件",
  note_links: "目标不可用的笔记链接",
  task_links: "指向不可用笔记的任务关联",
  periods: "目标不可用的周期记录",
};
type Report = { version: string; counts: Record<keyof typeof types, number> };
export function Diagnostics() {
  const [data, set] = useState<Report>(),
    [busy, lock] = useState(false),
    [error, fail] = useState(false);
  return (
    <>
      <button
        className="secondary"
        disabled={busy}
        onClick={async () => {
          lock(true);
          fail(false);
          try {
            set(await api<Report>("/maintenance/check"));
          } catch {
            fail(true);
          } finally {
            lock(false);
          }
        }}
      >
        {busy ? "正在检查…" : "只读体检"}
      </button>
      {error && <p role="alert">体检未完成，请检查主机连接。</p>}
      {data && (
        <Modal title="只读体检" onClose={() => set(undefined)}>
          <p>回收站中的目标也会计入。未改动任何记录。</p>
          {Object.entries(data.counts).map(([key, value]) => (
            <p key={key}>
              {types[key as keyof typeof types]} · <strong>{value}</strong>
            </p>
          ))}
          <button
            className="secondary"
            onClick={() =>
              downloadBlob(
                new Blob([JSON.stringify(data, null, 2)], {
                  type: "application/json",
                }),
                "GuLuNote-diagnostics.json",
              )
            }
          >
            导出版本与计数
          </button>
        </Modal>
      )}
    </>
  );
}

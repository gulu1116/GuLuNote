import { findNote } from "../lib/domain";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useLibrary } from "../data/context";
import { checkNote } from "./WorkspaceRoute";
import { MarkdownView } from "./MarkdownView";
import { Icon, iconButton } from "./Primitives";

export default function ReferencePane({
  id,
  close,
  back,
}: {
  id: string;
  close: () => void;
  back: () => void;
}) {
  const { data, mode } = useLibrary();
  const [version, reload] = useState(0);
  const [result, set] = useState<
    { title: string; body: string } | { error: string }
  >();
  const source = findNote(data?.notes, id);
  useEffect(() => {
    let live = true;
    set(undefined);
    checkNote(id, data!, mode === "demo", () => live)
      .then((note) => {
        if (!live) return;
        if (!note) throw Error("暂时无法读取这篇笔记");
        set(note);
      })
      .catch((e) => {
        if (live) set({ error: e.message });
      });
    return () => {
      live = false;
    };
  }, [id, version, mode, source?.revision, data?.listingGeneration]);
  return (
    <>
      <div className="tools-head">
        <button className="text-button" onClick={back}>
          <Icon name="chevron-left" />
          工具
        </button>
        <strong>参考笔记</strong>
        {iconButton("refresh", "刷新参考笔记", () => reload((x) => x + 1), {
          title: "刷新参考笔记",
        })}
        {iconButton("close", "关闭参考笔记", close, { title: "关闭" })}
      </div>
      {!result ? (
        <p role="status">正在读取…</p>
      ) : "error" in result ? (
        <p role="alert">{result.error}</p>
      ) : (
        <article className="note-reference">
          <div className="reference-meta">
            <span>只读 · 已保存内容</span>
            <Link to={"/notes/" + encodeURIComponent(id)} onClick={close}>
              打开笔记
            </Link>
          </div>
          <h2>{result.title}</h2>
          <div className="reading-block">
            {result.body ? (
              <MarkdownView body={result.body} />
            ) : (
              <p>这篇笔记还没有正文。</p>
            )}
          </div>
        </article>
      )}
    </>
  );
}

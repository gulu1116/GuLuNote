import { useState } from "react";
import { createPortal } from "react-dom";
import { Modal } from "./Primitives";

export function PreviewImage({ src, alt }: { src: string; alt?: string }) {
  const [open, setOpen] = useState(false),
    [failed, setFailed] = useState(false);
  const [scale, setScale] = useState(100),
    [width, setWidth] = useState(0);
  const name = alt || "正文图片";
  if (failed)
    return (
      <span>
        图片无法预览，原文件仍保留：
        <a href={src} download={name}>
          {name}
        </a>
      </span>
    );
  return (
    <>
      <button
        type="button"
        aria-label={`查看图片：${name}`}
        onClick={() => {
          setScale(100);
          setOpen(true);
        }}
        style={{
          border: 0,
          padding: 0,
          background: "transparent",
          maxWidth: "100%",
          cursor: "zoom-in",
        }}
      >
        <img
          src={src}
          alt={name}
          loading="lazy"
          onError={() => setFailed(true)}
          onLoad={(e) => setWidth(e.currentTarget.naturalWidth)}
        />
      </button>
      {open &&
        createPortal(
          <Modal title="图片预览" onClose={() => setOpen(false)}>
            <label>
              缩放：{scale}%
              <input
                aria-label="图片缩放"
                type="range"
                min="25"
                max="300"
                step="25"
                value={scale}
                onChange={(e) => setScale(Number(e.target.value))}
              />
            </label>
            <a className="text-button" href={src} download={name}>
              下载原图
            </a>
            <div style={{ maxHeight: "65vh", overflow: "auto" }}>
              <img
                src={src}
                alt={name}
                style={{
                  width: width ? (width * scale) / 100 : `${scale}%`,
                  maxWidth: "none",
                  height: "auto",
                }}
              />
            </div>
          </Modal>,
          document.body,
        )}
    </>
  );
}

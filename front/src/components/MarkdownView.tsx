import { referenceTitles } from "../data/listing";
import { referencedNotes } from "../lib/note-links";
import { copyText } from "../lib/clipboard";
import { useEffect, useMemo, useRef, useState } from "react";
import ReactMarkdown, { defaultUrlTransform } from "react-markdown";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";
import rehypeKatex from "rehype-katex";
import rehypeRaw from "rehype-raw";
import rehypeSanitize from "rehype-sanitize";
import rehypeHighlight from "rehype-highlight";
import { PreviewImage } from "./PreviewImage";
import { markdownSchema, readingOptions, localAnchors } from "../lib/markdown";
import { useNavigate } from "react-router-dom";
import { useLibrary } from "../data/context";
import { type Asset, uid } from "../data/types";
import "katex/dist/katex.min.css";
export function useAssetUrl(asset: Asset | undefined) {
  const [url, setUrl] = useState("");
  useEffect(() => {
    if (!asset) {
      setUrl("");
      return;
    }
    if (asset.blob) {
      const blob = URL.createObjectURL(asset.blob);
      setUrl(blob);
      return () => URL.revokeObjectURL(blob);
    }
    setUrl(asset.url || `/api/v1/assets/${asset.id}/download`);
  }, [asset?.id, asset?.blob, asset?.url]);
  return url;
}
function AssetImage({ id, alt }: { id: string; alt?: string }) {
  const { data } = useLibrary();
  const asset = data!.assets.find((a) => a.id === id) || {
    id,
    noteId: "",
    name: alt || id,
    type: "",
    size: 0,
    createdAt: "",
  };
  const url = useAssetUrl(asset);
  return url ? (
    <PreviewImage src={url} alt={alt || asset?.name} />
  ) : (
    <span className="inline-note">[图片资源不存在：{alt || id}]</span>
  );
}
function AssetLink({
  id,
  children,
}: {
  id: string;
  children: React.ReactNode;
}) {
  const { data } = useLibrary();
  const asset = data!.assets.find((a) => a.id === id) || {
    id,
    noteId: "",
    name: id,
    type: "",
    size: 0,
    createdAt: "",
  };
  const url = useAssetUrl(asset);
  return url ? (
    <a href={url} download={asset?.name}>
      {children}
    </a>
  ) : (
    <span>附件已失效：{children}</span>
  );
}
function Diagram({ code }: { code: string }) {
  const ref = useRef<HTMLDivElement>(null),
    [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    setError("");
    import("mermaid")
      .then(async ({ default: mermaid }) => {
        mermaid.initialize({
          startOnLoad: false,
          securityLevel: "strict",
          theme: document.body.classList.contains("dark") ? "dark" : "neutral",
          suppressErrorRendering: true,
        });
        try {
          const { svg } = await mermaid.render("diagram-" + uid(), code);
          if (active && ref.current) ref.current.innerHTML = svg;
        } catch {
          if (active) setError("图表暂时无法渲染，源码已保留。");
        }
      })
      .catch(() => active && setError("图表模块加载失败，源码已保留。"));
    return () => {
      active = false;
    };
  }, [code]);
  return error ? (
    <div role="status">
      <p>{error}</p>
      <pre>
        <code>{code}</code>
      </pre>
    </div>
  ) : (
    <div className="diagram" ref={ref} />
  );
}

export function AnswerMarkdown({ body }: { body: string }) {
  return (
    <div className="reading-block ai-markdown">
      <MarkdownView body={body} />
    </div>
  );
}

export function MarkdownView({ body }: { body: string }) {
  const { data, notify, disconnected, mode } = useLibrary();
  const [lookup, setLookup] = useState<{
    key: string;
    titles: Map<string, string | null>;
  }>();
  // A partially loaded catalog cannot establish that a link is broken.
  const partial = !!data?.listingGeneration;
  const known = useMemo(
    () => new Map(data!.notes.map((n) => [n.id, n.title])),
    [data!.notes],
  );
  const missing =
    partial && !disconnected && body.includes("note:")
      ? [...referencedNotes(body)].filter((id) => !known.has(id)).join(",")
      : "";
  const key = data?.listingGeneration + "/" + missing;
  useEffect(() => {
    if (!missing) return;
    let active = true;
    const timer = setTimeout(() => {
      referenceTitles(missing.split(","))
        .then((titles) => {
          if (active) setLookup({ key, titles });
        })
        .catch(() => {
          // Keep the link usable. Opening it verifies the target independently.
          if (active) setLookup(undefined);
        });
    }, 120);
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [key, missing]);
  const navigate = useNavigate();
  const preferences = data!.preferences;
  return (
    <ReactMarkdown
      remarkPlugins={[
        remarkGfm,
        remarkMath,
        [
          readingOptions,
          {
            body,
            footnotes: preferences.footnotes,
            toc: preferences.toc || false,
          },
        ],
      ]}
      rehypePlugins={[
        ...(preferences.html ? [rehypeRaw] : []),
        [rehypeSanitize, markdownSchema],
        [
          rehypeHighlight,
          { detect: false, plainText: ["mermaid", "math", "text", "txt"] },
        ],
        localAnchors,
        [rehypeKatex, { throwOnError: false, strict: "ignore", trust: false }],
      ]}
      skipHtml={!preferences.html}
      urlTransform={(url) =>
        url.startsWith("note:") || url.startsWith("asset:")
          ? url
          : defaultUrlTransform(url)
      }
      components={{
        a({ href, children, node: _node, ...props }) {
          if (href?.startsWith("#"))
            return (
              <a {...props} href={href}>
                {children}
              </a>
            );
          if (href?.startsWith("note:")) {
            const id = href.slice(5);
            const remote = lookup?.key === key ? lookup.titles : undefined;
            const title = known.get(id) ?? remote?.get(id);
            if (title === null || (title === undefined && mode === "demo"))
              return <span title="原笔记已删除">{children}（已删除）</span>;
            if (title == null && !/^[a-f0-9-]{36}$/.test(id))
              return <span>{children}（无效引用）</span>;
            return (
              <button
                className="inline-link"
                title={title}
                onClick={() => navigate("/notes/" + encodeURIComponent(id))}
              >
                {props.title === "自动标题" && title ? title : children}
              </button>
            );
          }
          if (href?.startsWith("asset:"))
            return <AssetLink id={href.slice(6)}>{children}</AssetLink>;
          return (
            <a href={href} target="_blank" rel="noopener noreferrer">
              {children}
            </a>
          );
        },
        img({ src, alt }) {
          return src?.startsWith("asset:") ? (
            <AssetImage id={src.slice(6)} alt={alt} />
          ) : src ? (
            <PreviewImage src={src} alt={alt} />
          ) : (
            <span>图片地址缺失</span>
          );
        },
        pre({ children }) {
          return (
            <div className="code-container">
              <button
                className="text-button copy-code"
                onClick={(e) => {
                  const code =
                    e.currentTarget.parentElement?.querySelector(
                      "code",
                    )?.textContent;
                  if (code)
                    copyText(code)
                      .then(() => notify("代码已复制"))
                      .catch(() => notify("无法访问剪贴板，请选择代码后复制"));
                }}
              >
                复制
              </button>
              <pre>{children}</pre>
            </div>
          );
        },
        code({ className, children }) {
          const raw = String(children).replace(/\n$/, "");
          return className === "language-mermaid" ? (
            <Diagram code={raw} />
          ) : (
            <code className={className}>{children}</code>
          );
        },
      }}
    >
      {body}
    </ReactMarkdown>
  );
}

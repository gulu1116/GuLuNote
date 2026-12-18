import type { AIContext } from "../data/types";
import { globalCoverage, materialNames } from "./question-materials";
import { conversationPurposes } from "./conversations";

const purposes: Record<string, string> = {
  ...conversationPurposes,
  analysis: "笔记分析",
  project: "项目接续",
  study: "学习卡片",
  rewrite: "改写选段",
  collection: "筛选合集",
};

export type ApplyOrigin = {
  library_id: string;
  library_epoch: string;
  authorization_version: string;
  edit_token: string;
};
export function originalProof(origin?: ApplyOrigin) {
  if (!origin?.edit_token) throw Error("原授权已失效，请保留输入并重新预览");
  const { library_id, library_epoch, authorization_version, edit_token } =
    origin;
  return { library_id, library_epoch, authorization_version, edit_token };
}

export type SendPreview = {
  confirmation: string;
  expires: number;
  previews: Array<{
    provider: { display_name: string; model: string; revision: string };
    scope_label: string;
    scope?: { include_global?: boolean };
    context?: Partial<AIContext>;
    purpose: string;
    question: string;
    derived_steps: boolean;
    history_ids: string[];
    excluded: unknown[];
    payloads: { step: number; bytes: number; sha256: string }[];
    sources: {
      title: string;
      path_json: string[];
      source_revision: string;
      source_kind?: keyof typeof materialNames;
      source_id?: string;
      note_id?: string;
      excerpt: string;
      metadata_json?: { partial?: boolean };
    }[];
  }>;
};

// Use text nodes for untrusted note titles, excerpts and history.
export function confirmScope(preview: SendPreview) {
  const previous = document.activeElement as HTMLElement | null;
  const dialog = document.createElement("dialog");
  dialog.className = "detail-dialog";
  dialog.setAttribute("aria-label", "核对本次发送");
  const add = (parent: HTMLElement, tag: string, text = "", className = "") => {
    const node = document.createElement(tag);
    node.textContent = text;
    node.className = className;
    parent.append(node);
    return node;
  };
  add(dialog, "h2", "核对本次发送", "dialog-head");
  const body = add(dialog, "div", "", "detail-body");
  body.style.overflowWrap = "anywhere";
  add(
    body,
    "p",
    "确认有效至 " +
      new Date(preview.expires * 1000).toLocaleTimeString("zh-CN") +
      "。提交后可停止后续发送，已交付的内容无法撤回。",
  );
  for (const view of preview.previews) {
    const p = view.provider;
    add(
      body,
      "h3",
      [p.display_name, p.model, "版本 " + p.revision]
        .filter(Boolean)
        .join(" · "),
    );
    add(
      body,
      "p",
      (purposes[view.purpose] || view.purpose) +
        " · " +
        view.scope_label +
        " · 历史 " +
        view.history_ids.length +
        " 轮 · 排除 " +
        view.excluded.length +
        " 项",
    );
    add(body, "blockquote", view.question);
    if (view.scope?.include_global) {
      add(body, "strong", "本次选取 " + view.sources.length + " 份资料");
      for (const line of globalCoverage(view.context ?? {}))
        add(body, "p", line, "inline-note");
    }
    for (const source of view.sources) {
      const item = add(body, "details");
      add(
        item,
        "summary",
        [
          source.source_kind &&
            !source.path_json.includes(materialNames[source.source_kind]) &&
            materialNames[source.source_kind],
          ...source.path_json,
          source.title,
        ]
          .filter(Boolean)
          .join(" / ") +
          " r" +
          source.source_revision +
          (source.metadata_json?.partial ? "（部分内容）" : ""),
      );
      add(item, "p", source.source_id || source.note_id);
      add(item, "p", source.excerpt).style.whiteSpace = "pre-wrap";
    }
    const detail = add(body, "details");
    add(detail, "summary", "查看发送步骤、完整清单、页码与排除原因");
    for (const call of view.payloads)
      add(
        detail,
        "p",
        "步骤 " +
          call.step +
          " · " +
          call.bytes +
          " 字节 · SHA-256 " +
          call.sha256,
        "inline-note",
      );
    if (!view.payloads.length) add(body, "p", "本次没有可发送的资料。");
    if (view.derived_steps)
      add(body, "p", "后续分段汇总或工具步骤只可使用本次资料和本次返回内容。");
    add(detail, "pre", JSON.stringify(view, null, 2)).style.whiteSpace =
      "pre-wrap";
  }
  const footer = add(dialog, "div", "", "dialog-foot");
  const cancel = add(footer, "button", "返回修改", "secondary");
  const accept = add(footer, "button", "确认本次发送", "primary");
  return new Promise<boolean>((resolve) => {
    cancel.onclick = () => dialog.close("cancel");
    accept.onclick = () => dialog.close("send");
    dialog.onclose = () => {
      dialog.remove();
      if (previous?.isConnected) previous.focus();
      resolve(dialog.returnValue === "send");
    };
    document.body.append(dialog);
    dialog.showModal();
    cancel.focus();
  });
}

export function pageNumbers(text: string) {
  const pages: number[] = [];
  for (const item of text.split(/[,，]/)) {
    const match = /^\s*([1-9]\d{0,5})(?:\s*-\s*([1-9]\d{0,5}))?\s*$/.exec(item);
    if (!match) throw Error("请填写 PDF 页码，例如 1-2,4");
    const first = Number(match[1]),
      last = Number(match[2] || match[1]);
    if (last < first || last - first + pages.length >= 4)
      throw Error("请按顺序选择最多四页");
    for (let n = first; n <= last; n++) {
      if (pages.includes(n)) throw Error("PDF 页码不可重复");
      pages.push(n);
    }
  }
  return pages;
}

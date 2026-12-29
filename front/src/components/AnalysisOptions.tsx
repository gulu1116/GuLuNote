import { useState } from "react";
import { useLibrary } from "../data/context";
import { rootOptions } from "../data/listing";
import { type Note, type Section, sectionNames } from "../data/types";
import { type AnalysisResult } from "../lib/analysis";
import { folderPath } from "../lib/domain";
import { FolderSelect } from "./FolderPicker";
import { ErrorMessage } from "./Primitives";
import {
  useAnalysisSelection,
  type AnalysisSelection,
  type SelectionDraft,
} from "../hooks/analysis-selection";
export type { AnalysisSelection } from "../hooks/analysis-selection";

export function analysisDestination(
  output: NonNullable<AnalysisResult["result_json"]>,
  value: AnalysisSelection,
  folders: Parameters<typeof folderPath>[0],
  section: Section,
) {
  const path = (id: string) =>
    output.folder_context?.find((f) => f.folder_id === id)?.path.join(" / ") ||
    folderPath(folders, id, section);
  const proposal = value.folder.startsWith("new:")
    ? output.new_folder_proposals?.[Number(value.folder.slice(4))]
    : undefined;
  let custom:
    | {
        folder_id?: string;
        new_folder_proposal?: { parent_id: string; segments: string[] };
        target_path: string[];
      }
    | undefined;
  try {
    if (value.folder.startsWith("custom:")) {
      const parsed = JSON.parse(value.folder.slice(7));
      if (
        Array.isArray(parsed?.target_path) &&
        (!parsed.new_folder_proposal ||
          Array.isArray(parsed.new_folder_proposal.segments))
      )
        custom = parsed;
    }
  } catch {
    /* Invalid saved choices remain unapplied. */
  }
  const target = custom
    ? [
        ...custom.target_path,
        ...(custom.new_folder_proposal?.segments || []),
      ].join(" / ")
    : proposal
      ? `${path(proposal.parent_id)} / ${proposal.segments.join(" / ")}`
      : value.folder
        ? path(value.folder)
        : "暂不改变位置";
  return { path, proposal, custom, target };
}

export function AnalysisOptions({
  result,
  note,
  value,
  onChange,
  draft,
  disabled = false,
}: {
  result: AnalysisResult;
  note: Note;
  value: AnalysisSelection;
  onChange: (v: AnalysisSelection) => void;
  draft?: SelectionDraft | null;
  disabled?: boolean;
}) {
  const { data } = useLibrary();
  const { change, saving, error } = useAnalysisSelection(
    result,
    onChange,
    draft,
  );
  const [editing, setEditing] = useState(false),
    [section, setSection] = useState<Section>(
      note.section === "inbox" ? "work" : note.section,
    );
  const [folder, setFolder] = useState<string | null>(null),
    [segments, setSegments] = useState("");
  const roots = Object.fromEntries(
    rootOptions().map(({ code, id }) => [code, id]),
  );
  const output = result.result_json;
  if (!output) return null;
  const { path, proposal, custom, target } = analysisDestination(
    output,
    value,
    data!.folders,
    note.section,
  );
  const reason =
    proposal?.reason ||
    output.folder_candidates.find((f) => f.folder_id === value.folder)?.reason;
  const proposedPath = custom?.new_folder_proposal || proposal;
  const normalize = (name: string) =>
    name.normalize("NFKC").trim().toLocaleLowerCase();
  let parentId: string | null = proposedPath?.parent_id || null;
  const parentFolder = data!.folders.find((f) => f.id === parentId);
  const targetSection =
    parentFolder?.section ||
    Object.entries(roots).find(([, id]) => id === parentId)?.[0] ||
    section;
  if (!parentFolder) parentId = null;
  let missingParent = false;
  const pathParts = proposedPath?.segments.map((name) => {
    const siblings = missingParent
      ? []
      : data!.folders.filter(
          (f) => f.section === targetSection && f.parentId === parentId,
        );
    const existing = siblings.find(
      (f) => normalize(f.name) === normalize(name),
    );
    const similar = existing
      ? []
      : siblings
          .filter((f) => {
            const a = normalize(f.name),
              b = normalize(name);
            return (
              Math.min(a.length, b.length) >= 2 &&
              (a.includes(b) || b.includes(a))
            );
          })
          .slice(0, 3);
    parentId = existing?.id || null;
    missingParent ||= !existing;
    return { name, existing: !!existing, similar };
  });
  return (
    <>
      <h3>建议归类位置</h3>
      <div className="classification-preview">
        <strong>{target}</strong>
        {!!pathParts?.length && (
          <div className="classification-path-parts">
            {pathParts.map((p, i) => (
              <span key={i}>
                {p.name} <small>（{p.existing ? "已有" : "将新建"}）</small>
                {i < pathParts.length - 1 ? " / " : ""}
              </span>
            ))}
          </div>
        )}
        {pathParts?.some((p) => p.similar.length) && (
          <p role="status">
            同级有相近目录：
            {pathParts.flatMap((p) => p.similar.map((f) => f.name)).join("、")}
            。请核对是否复用；不会自动合并。
          </p>
        )}
        {reason && <p>{reason}</p>}
        {(proposal || custom?.new_folder_proposal) && (
          <p className="inline-note">确认后创建缺少的目录；同名目录会复用。</p>
        )}
        {value.folder === note.folderId && <p>当前位置合适，无需重复移动。</p>}
      </div>
      <div className="action-row">
        <button
          className="secondary"
          disabled={disabled}
          onClick={() => setEditing(!editing)}
        >
          修改位置
        </button>
        <button
          className="text-button"
          disabled={disabled}
          onClick={() => change({ ...value, folder: "" })}
        >
          暂不整理位置
        </button>
      </div>
      {!!(
        output.folder_candidates.length || output.new_folder_proposals?.length
      ) && (
        <select
          className="form-input"
          aria-label="目录建议（确认后才移动）"
          value={value.folder.startsWith("custom:") ? "custom" : value.folder}
          disabled={disabled}
          onChange={(e) => change({ ...value, folder: e.target.value })}
        >
          <option value="">保持当前位置</option>
          {custom && <option value="custom">自选：{target}</option>}
          {output.folder_candidates.map((f) => (
            <option key={f.folder_id} value={f.folder_id}>
              {path(f.folder_id)} · {f.reason}
            </option>
          ))}
          {output.new_folder_proposals?.map((p, i) => (
            <option key={i} value={`new:${i}`}>
              新建 {path(p.parent_id)} / {p.segments.join(" / ")} · {p.reason}
            </option>
          ))}
        </select>
      )}
      {editing && (
        <fieldset disabled={disabled}>
          <legend>选择或新建目录</legend>
          <FolderSelect
            section={section}
            folderId={folder}
            allowedSections={["work", "study", "life"]}
            onChange={(s, f) => {
              setSection(s);
              setFolder(f);
            }}
          />
          <label>
            在此新建（可选，最多三级，用 / 分隔）
            <input
              className="form-input"
              aria-label="新目录路径"
              value={segments}
              onChange={(e) => setSegments(e.target.value)}
              maxLength={765}
            />
          </label>
          <button
            className="secondary"
            disabled={
              !roots[section] ||
              segments.split("/").filter((s) => s.trim()).length > 3
            }
            onClick={() => {
              const parent = folder || roots[section],
                names = (
                  folder
                    ? folderPath(data!.folders, folder, section)
                    : sectionNames[section]
                ).split(" / ");
              const parts = segments
                .split("/")
                .map((s) => s.trim())
                .filter(Boolean);
              change({
                ...value,
                folder:
                  "custom:" +
                  JSON.stringify({
                    ...(parts.length
                      ? {
                          new_folder_proposal: {
                            parent_id: parent,
                            segments: parts,
                          },
                        }
                      : { folder_id: parent }),
                    target_path: names,
                  }),
              });
              setEditing(false);
            }}
          >
            使用这个位置
          </button>
        </fieldset>
      )}
      <h3>标签建议</h3>
      {!output.tag_suggestions.length && (
        <p className="inline-note">没有标签建议。</p>
      )}
      {output.tag_suggestions.map((tag) => (
        <label className="checkline" key={tag}>
          <input
            type="checkbox"
            disabled={disabled || note.tags.includes(tag)}
            checked={note.tags.includes(tag) || value.tags.includes(tag)}
            onChange={(e) =>
              change({
                ...value,
                tags: e.target.checked
                  ? [...value.tags, tag]
                  : value.tags.filter((t) => t !== tag),
              })
            }
          />
          {tag}
          {note.tags.includes(tag) && "（已有）"}
        </label>
      ))}
      <p className="inline-note" role="status">
        {saving ? "正在保存选择…" : "选择会保存，可稍后继续。"}
      </p>
      <ErrorMessage message={error} />
      <details>
        <summary>摘要与依据</summary>
        <p>{output.summary}</p>
        <p className="inline-note">
          关键词：{output.keywords.join("、") || "无"}
          ；建议根据当前已读取的正文生成，确认前可对照原文。
        </p>
      </details>
    </>
  );
}

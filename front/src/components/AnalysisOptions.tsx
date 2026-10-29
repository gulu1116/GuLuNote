import { useLibrary } from "../data/context";
import { type Note } from "../data/types";
import { type AnalysisResult } from "../lib/analysis";
import { folderPath } from "../lib/domain";

export type AnalysisSelection = { folder: string; tags: string[] };
export function AnalysisOptions({
  result,
  note,
  value,
  onChange,
  disabled = false,
}: {
  result: AnalysisResult;
  note: Note;
  value: AnalysisSelection;
  onChange: (selection: AnalysisSelection) => void;
  disabled?: boolean;
}) {
  const { data } = useLibrary();
  const output = result.result_json;
  if (!output) return null;
  const path = (id: string) =>
    output.folder_context?.find((f) => f.folder_id === id)?.path.join(" / ") ||
    folderPath(data!.folders, id, note.section);
  return (
    <>
      <h3>摘要</h3>
      <p>{output.summary}</p>
      <p className="inline-note">
        关键词：{output.keywords.join("、") || "无"}
      </p>
      <h3>建议位置</h3>
      <select
        className="form-input"
        aria-label="目录建议（确认后才移动）"
        value={value.folder}
        disabled={disabled}
        onChange={(e) => onChange({ ...value, folder: e.target.value })}
      >
        <option value="">保持当前目录</option>
        {output.folder_candidates.map((f) => (
          <option key={f.folder_id} value={f.folder_id}>
            {path(f.folder_id)} · {f.reason}
          </option>
        ))}
        {(output.new_folder_proposals || []).map((p, i) => (
          <option key={i} value={`new:${i}`}>
            新建 {path(p.parent_id)} / {p.segments.join(" / ")} · {p.reason}
          </option>
        ))}
      </select>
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
              onChange({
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
    </>
  );
}

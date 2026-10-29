import { useState } from "react";
import { useLibrary } from "../data/context";
import { sectionNames, type Section } from "../data/types";
import { folderPath, notesInScope } from "../lib/domain";
import { Icon } from "./Primitives";

export function ScopePicker({
  value,
  selected,
  onChange,
  onSelect,
  includeArchived = false,
}: {
  includeArchived?: boolean;
  value: string;
  selected: string[];
  onChange: (value: string) => void;
  onSelect: (selected: string[]) => void;
}) {
  const { data } = useLibrary();
  const [query, setQuery] = useState("");
  const search = query.trim().toLocaleLowerCase();
  const notes = data!.notes.filter((n) => includeArchived || !n.archivedAt);
  const matches = notes.filter((n) =>
    `${n.title} ${folderPath(data!.folders, n.folderId, n.section)}`
      .toLocaleLowerCase()
      .includes(search),
  );
  const noteIds = new Set(matches.map((n) => n.id));
  const visibleFolders = new Set<string>();
  const revealFolders = new Set<string>();
  const addAncestors = (id: string | null, set: Set<string>) => {
    let folder = data!.folders.find((f) => f.id === id);
    while (folder && !set.has(folder.id)) {
      set.add(folder.id);
      folder = data!.folders.find((f) => f.id === folder!.parentId);
    }
  };
  addAncestors(
    data!.notes.find((n) => n.id === value)?.folderId || value,
    revealFolders,
  );
  for (const n of matches) addAncestors(n.folderId, visibleFolders);
  for (const f of data!.folders) {
    if (
      !search ||
      folderPath(data!.folders, f.id, f.section)
        .toLocaleLowerCase()
        .includes(search)
    )
      addAncestors(f.id, visibleFolders);
  }
  const noteRows = (section: Section, parent: string | null) =>
    notes
      .filter(
        (n) =>
          n.section === section && n.folderId === parent && noteIds.has(n.id),
      )
      .map((n) => {
        const path = folderPath(data!.folders, n.folderId, n.section);
        return value === "selected" ? (
          <label
            className="scope-note"
            key={n.id}
            title={`${path} / ${n.title}`}
          >
            <input
              type="checkbox"
              checked={selected.includes(n.id)}
              onChange={(e) =>
                onSelect(
                  e.target.checked
                    ? [...selected, n.id]
                    : selected.filter((id) => id !== n.id),
                )
              }
            />
            <span>
              {n.title}
              <small>{path}</small>
            </span>
          </label>
        ) : (
          <button
            className="scope-option"
            key={n.id}
            aria-pressed={value === n.id}
            title={`${path} / ${n.title}`}
            onClick={() => onChange(n.id)}
          >
            <Icon name="book" />
            <span>
              {n.title}
              <small>{path}</small>
            </span>
          </button>
        );
      });
  const folders = (section: Section, parent: string | null): React.ReactNode =>
    data!.folders
      .filter(
        (f) =>
          f.section === section &&
          f.parentId === parent &&
          visibleFolders.has(f.id),
      )
      .map((f) => (
        <details
          key={`${f.id}:${!!search}`}
          open={
            search || value === "selected" || revealFolders.has(f.id)
              ? true
              : undefined
          }
        >
          <summary>
            <button
              className="scope-option"
              aria-pressed={value === f.id}
              title={folderPath(data!.folders, f.id, section)}
              disabled={value === "selected"}
              onClick={(e) => {
                e.preventDefault();
                onChange(f.id);
              }}
            >
              <Icon name="folder" />
              <span>{f.name}</span>
            </button>
          </summary>
          <div className="scope-children">
            {folders(section, f.id)}
            {noteRows(section, f.id)}
          </div>
        </details>
      ));
  const count = notesInScope(
    data!.notes,
    data!.folders,
    value === "selected" ? selected : value,
    includeArchived,
  ).length;
  return (
    <>
      <input
        className="form-input"
        aria-label="查找问答资料"
        placeholder="按笔记名称或完整路径查找"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
      />
      <div className="action-row scope-modes">
        <button
          className="secondary"
          aria-pressed={value === "all"}
          onClick={() => onChange("all")}
        >
          全知识库
        </button>
        <button
          className="secondary"
          aria-pressed={value === "selected"}
          onClick={() => onChange("selected")}
        >
          指定多篇笔记
        </button>
      </div>
      <div className="scope-tree" role="group" aria-label="选择问答范围">
        {Object.entries(sectionNames).map(([s, name]) => {
          const section = s as Section;
          if (
            search &&
            !matches.some((n) => n.section === section) &&
            !data!.folders.some(
              (f) => f.section === section && visibleFolders.has(f.id),
            )
          )
            return null;
          return (
            <details key={`${s}:${!!search}`} open>
              <summary>
                <button
                  className="scope-option"
                  disabled={value === "selected"}
                  aria-pressed={value === s}
                  onClick={(e) => {
                    e.preventDefault();
                    onChange(s);
                  }}
                >
                  <Icon name="folder" />
                  {name}
                </button>
              </summary>
              <div className="scope-children">
                {folders(section, null)}
                {noteRows(section, null)}
              </div>
            </details>
          );
        })}
        {search && !matches.length && !visibleFolders.size && (
          <p>没有找到匹配的资料。</p>
        )}
      </div>
      <p className="inline-note" role="status">
        当前范围可查阅 {count} 篇笔记
        {value === "selected"
          ? `，已选 ${selected.length} 篇`
          : "（包含子文件夹）"}
        。
      </p>
    </>
  );
}

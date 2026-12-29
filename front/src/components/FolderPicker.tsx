import { openBranch } from "../data/listing";
import { useState } from "react";
import { useLibrary } from "../data/context";
import { sectionNames, type Folder, type Section } from "../data/types";
import { folderPath } from "../lib/domain";

export function folderOptions(folders: Folder[], choices = folders) {
  return choices.map((f) => (
    <option key={f.id} value={f.id}>
      {folderPath(folders, f.id, f.section)}
    </option>
  ));
}

export function FolderSelect({
  section,
  folderId,
  onChange,
  exclude,
  allowedSections,
}: {
  section: Section;
  folderId: string | null;
  onChange: (s: Section, f: string | null) => void;
  exclude?: Set<string>;
  allowedSections?: Section[];
}) {
  const { data, replace, notify } = useLibrary();
  const [query, setQuery] = useState("");
  const needle = query.toLowerCase();
  return (
    <div className="folder-picker">
      <label>
        分区
        <select
          className="form-input"
          aria-label="目标分区"
          value={section}
          onChange={(e) => {
            setQuery("");
            onChange(e.target.value as Section, null);
          }}
        >
          {Object.entries(sectionNames)
            .filter(
              ([id]) =>
                !allowedSections || allowedSections.includes(id as Section),
            )
            .map(([id, name]) => (
              <option key={id} value={id}>
                {name}
              </option>
            ))}
        </select>
      </label>
      <input
        className="form-input"
        data-transient
        aria-label="查找目标文件夹"
        placeholder="查找目标文件夹"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
      />
      <div className="folder-options" role="group" aria-label="目标目录">
        <button
          type="button"
          className={`tree-row ${!folderId ? "active" : ""}`}
          aria-pressed={!folderId}
          onClick={() => onChange(section, null)}
        >
          分区根目录
        </button>
        {data!.folders.map((f) => {
          if (f.section !== section || exclude?.has(f.id)) return null;
          const path = folderPath(data!.folders, f.id, section);
          if (needle && !path.toLowerCase().includes(needle)) return null;
          return (
            <button
              type="button"
              key={f.id}
              className={`tree-row ${folderId === f.id ? "active" : ""}`}
              aria-pressed={folderId === f.id}
              onClick={() => {
                onChange(section, f.id);
                if (data!.listingGeneration)
                  void openBranch(f.id)
                    .then(replace)
                    .catch((e) => notify(e.message));
              }}
            >
              {path}
            </button>
          );
        })}
      </div>
    </div>
  );
}

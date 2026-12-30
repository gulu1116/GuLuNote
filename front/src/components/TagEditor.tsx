import { useId, useState } from "react";
import { addTag, missingTag } from "../lib/tags";

function TagInput({ id, onAdd }: { id: string; onAdd: (name: string) => void }) {
  const [input, setInput] = useState("");
  const add = () => {
    const next = input.trim();
    if (next) {
      onAdd(next);
      setInput("");
    }
  };
  return (
    <input
      className="form-input"
      list={id}
      aria-label="添加标签"
      placeholder="输入标签，回车添加"
      value={input}
      onChange={(e) => setInput(e.target.value)}
      onBlur={add}
      onKeyDown={(e) => {
        if (e.key === "Enter" && !e.nativeEvent.isComposing) {
          e.preventDefault();
          add();
        }
      }}
    />
  );
}

export function TagEditor({
  value,
  onChange,
  suggestions,
}: {
  value: string[];
  onChange: (v: string[]) => void;
  suggestions: string[];
}) {
  const id = useId();
  return (
    <div>
      <span>标签</span>
      <div className="tag-editor">
        {value.map((t) => (
          <button
            key={t}
            type="button"
            aria-label={`移除标签${t}`}
            onClick={() => onChange(value.filter((v) => v !== t))}
          >
            {t} ×
          </button>
        ))}
        <TagInput id={id} onAdd={(name) => onChange(addTag(value, name))} />
        <datalist id={id}>
          {suggestions.filter(missingTag(value)).map((tag) => (
            <option key={tag} value={tag} />
          ))}
        </datalist>
      </div>
    </div>
  );
}

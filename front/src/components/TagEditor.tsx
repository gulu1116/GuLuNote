import { useId, useState } from "react";
export function TagEditor({
  value,
  onChange,
  suggestions,
}: {
  value: string[];
  onChange: (v: string[]) => void;
  suggestions: string[];
}) {
  const [input, setInput] = useState("");
  const id = useId();
  const add = () => {
    const next = input.trim();
    if (next) {
      onChange([...new Set([...value, next])]);
      setInput("");
    }
  };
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
        <datalist id={id}>
          {suggestions
            .filter((t) => !value.includes(t))
            .map((t) => (
              <option key={t} value={t} />
            ))}
        </datalist>
      </div>
    </div>
  );
}

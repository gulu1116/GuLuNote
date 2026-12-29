import { useLibrary } from "../data/context";
import { taskLinks } from "../data/tasks";
export function TaskSourcesPicker({
  notes,
  selected,
  disabled,
  onChange,
}: {
  notes?: ReadonlySet<string>;
  selected: string[];
  disabled?: boolean;
  onChange: (ids: string[]) => void;
}) {
  const { data } = useLibrary();
  const choices = notes
    ? data!.tasks.filter((t) =>
        taskLinks(t).some((l) => !l.is_broken && notes.has(l.note_id)),
      )
    : data!.tasks;
  return (
    <fieldset disabled={disabled}>
      <legend>逐项选择待办（最多四项）</legend>
      {choices.map((t) => (
        <label key={t.id} className="checkline">
          <input
            type="checkbox"
            checked={selected.includes(t.id)}
            disabled={selected.length >= 4 && !selected.includes(t.id)}
            onChange={(e) =>
              onChange(
                e.target.checked
                  ? [...selected, t.id]
                  : selected.filter((id) => id !== t.id),
              )
            }
          />
          {t.title} · {t.id}
        </label>
      ))}
      {!choices.length && <p>当前已加载范围没有可选待办。</p>}
      {selected
        .filter((id) => !choices.some((t) => t.id === id))
        .map((id) => (
          <button
            key={id}
            onClick={() => onChange(selected.filter((i) => i !== id))}
          >
            移除未载入的待办 {id}
          </button>
        ))}
    </fieldset>
  );
}

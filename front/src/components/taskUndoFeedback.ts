// 成功数只看本次点击。冲突项可能已出队，查号时其余项仍在队内。
export function taskUndoFeedback<T>(
  undo: T[],
  waiting: T[],
  usable: (task: T) => boolean,
  rejected: number,
  result?: { succeeded: number; checked: boolean },
) {
  const pending = waiting.length;
  const ready = undo.filter((t) => !waiting.includes(t) && usable(t)).length;
  // 一项过期就会暂停整批撤销。其余有效项只能从「全部」单独选择。
  const stale = undo.length - pending - ready;
  const changed = rejected + stale;
  const button = pending
    ? "核对撤销 1 项"
    : stale
      ? "撤销已暂停"
      : `撤销解除 ${ready} 项`;
  if (!result && !pending && !changed) return { status: "", button };

  const success = result
    ? `本次撤销成功 ${result.succeeded} 项${result.checked && result.succeeded ? "（已按原号核对）" : ""}。`
    : "";
  const summary = `需重读重选 ${changed} 项，待查原号 ${pending} 项，仍可撤销 ${stale ? 0 : ready} 项。`;
  const hint = [
    pending && undo.length > 1 ? "先按原号核对一项，其他项需另行点击。" : "",
    changed ? "请重读已变化的事项，在「全部」中重新选择。" : "",
    stale && ready ? `另有 ${ready} 项需从「全部」重选后确认。` : "",
  ].join("");
  return { status: success + summary + hint, button };
}

import type { Node } from "@tiptap/pm/model";

export type Range = { from: number; to: number };
export type Frame = Range & { body: string };
export type EditorSelection = Range & { text: string; prefix: string };

export function selectedText(
  body: string,
  from: number,
  to: number,
): EditorSelection | null {
  return to > from
    ? { from, to, text: body.slice(from, to), prefix: body.slice(0, from) }
    : null;
}

// One stack per open editor, independent of the lifetime of either view.
export class BodyHistory {
  private past: Frame[] = [];
  private future: Frame[] = [];
  private composing = false;
  get canUndo() {
    return !!this.past.length;
  }
  get canRedo() {
    return !!this.future.length;
  }
  record(before: Frame, composing: boolean) {
    if (!this.composing || !composing) this.past.push(before);
    this.composing = composing;
    this.future = [];
    let bytes = 0;
    for (let i = this.past.length - 1; i >= 0; i--) {
      bytes += this.past[i].body.length * 2;
      if (
        i < this.past.length - 1 &&
        (bytes > 8388608 || this.past.length - i > 100)
      ) {
        this.past.splice(0, i + 1);
        break;
      }
    }
  }
  finishComposition() {
    this.composing = false;
  }
  // The native command already changed the document. Move the shared
  // cursor once, including any adjacent edits CodeMirror grouped together.
  follow(current: Frame, target: string, redo: boolean, steps = 1) {
    const branch = redo ? this.future : this.past;
    // A group may visit the same text multiple times. Prefer its full span,
    // then match by body if IME composition coalesced the shared frames.
    let i = branch.length - steps;
    if (branch[i]?.body !== target) {
      i = branch.length - 1;
      while (i >= 0 && branch[i].body !== target) i--;
      if (i < 0 && target === current.body) return;
    }
    // A real undo can extend beyond the shared stack's retention limit.
    branch.splice(Math.max(0, i));
    (redo ? this.past : this.future).push(current);
    this.composing = false;
  }
  step(current: Frame, redo: boolean) {
    const target = (redo ? this.future : this.past).pop();
    if (target) (redo ? this.past : this.future).push(current);
    this.composing = false;
    return target;
  }
}

// Map actual text nodes in document order. Never search a selected substring
// globally: identical runs in two paragraphs must keep distinct offsets.
export function selectionMap(doc: Node, source: string) {
  const spans: { rich: number; md: number; length: number }[] = [];
  let cursor = 0,
    reliable = true;
  doc.descendants((node, pos) => {
    if (!reliable) return false;
    if (node.type.name === "rawMarkdown") {
      const raw = String(node.attrs.source);
      const at = source.indexOf(raw, cursor);
      if (at === -1) reliable = false;
      else cursor = at + raw.length;
    }
    if (!node.isText || !node.text) return;
    const at = source.indexOf(node.text, cursor);
    if (at === -1) {
      reliable = false;
      return;
    }
    spans.push({ rich: pos, md: at, length: node.text.length });
    cursor = at + node.text.length;
  });
  const convert = (offset: number, end: boolean, toRich: boolean) => {
    const input = toRich ? "md" : "rich",
      output = toRich ? "rich" : "md";
    // In both coordinates spans are ordered, with only endpoints in common.
    let low = 0, high = spans.length;
    while (low < high) {
      const mid = (low + high) >>> 1;
      const s = spans[mid];
      if (s[input] + s.length < offset) low = mid + 1;
      else high = mid;
    }
    const next = spans[low + 1];
    const s = !end && next?.[input] === offset ? next : spans[low];
    if (s && offset >= s[input]) return s[output] + offset - s[input];
  };
  return (range: Range, toRich = false): Range | undefined => {
    const from = convert(range.from, false, toRich),
      to = convert(range.to, range.to > range.from, toRich);
    if (from !== undefined && to !== undefined && to >= from) return { from, to };
  };
}

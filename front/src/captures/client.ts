import { groupBy } from "../lib/group-by";
import type { Proof } from "../data/operations";
import { capabilities } from "../data/session";

export const CAPTURE_LIMIT = 20_000;

export type Target = {
  conversion_id: string;
  target_id: string;
  target_type: "note" | "task" | "project";
  line_id: string | null;
  created_at: string;
};
export type Source = Proof & {
  markdown: string;
  targets: Target[];
  assets: { id: string; name: string; mime: string }[];
};
type Check = {
  position: number;
  checked: boolean;
  excerpt: string;
  line_id?: string | null;
};
export type Line = Check & {
  line_id: string;
  block_id: string;
  heading: string;
  line_hash: string;
};
export type Capture = Source & {
  checkboxes?: Check[];
  day_key: string;
  captured_at: string;
  timezone: string;
  synced_at: string;
  projection_state: string;
  processed: boolean;
  source?: string;
  note_id?: string;
  trashed_at?: string;
};
export type Timeline = {
  items: Capture[];
  next_before?: string;
  today: string;
};
export const flags = () => capabilities() || {};
export function targetsByLine(source: Source) {
  const grouped = groupBy(source.targets, (t) => t.line_id);
  return (id: string) => {
    const targets = grouped.get(id) ?? [];
    return { targets, promoted: targets.some((t) => t.target_type === "task") };
  };
}

export function timeLabel(row: Capture) {
  return new Date(row.captured_at).toLocaleTimeString("zh-CN", {
    timeZone: row.timezone,
    hour12: false,
    hour: "2-digit",
    minute: "2-digit",
  });
}
export const targetUrl = (t: Target) =>
  t.target_type === "note"
    ? "/notes/" + t.target_id
    : t.target_type === "project"
      ? "/projects/" + t.target_id
      : "/planner?task=" + t.target_id;
export const message = (error: unknown) =>
  error instanceof Error ? error.message : "请重新连接并核对原记录";

export function toggleLine(body: string, item: Check) {
  const lines = body.split(/(\r\n|\n|\r)/);
  const i = item.position * 2;
  const match = lines[i]?.match(
    /^((?:[ \t]*>[ \t]*)*[ \t]*(?:(?:[-*+]|\d+[.)])[ \t]+)?)\[([ xX])\](?:[ \t]+|$)(.*)$/,
  );
  if (
    !match ||
    match[3] !== item.excerpt ||
    (match[2] !== " ") !== item.checked
  )
    throw Error("原行已变化，请打开正文核对");
  const pos = match[1].length + 1;
  lines[i] =
    lines[i].slice(0, pos) +
    (item.checked ? " " : "x") +
    lines[i].slice(pos + 1);
  return lines.join("");
}

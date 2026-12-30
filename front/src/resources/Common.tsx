import { type Controls, type Entry, type FileEntry } from "./model";
import { titleOption } from "../components/options";

export function projectOptions(projects: Entry[]) {
  return projects
    .filter((p) => p.status !== "Done" && p.status !== "Cancelled")
    .map(titleOption);
}

export function Star({
  c,
  kind,
  id,
}: {
  c: Controls;
  kind: string;
  id: string;
}) {
  const saved = c.data.stars.find((s) => s.kind === kind && s.target_id === id);
  return (
    <button
      type="button"
      className="text-button"
      aria-pressed={!!saved}
      aria-label={saved ? "取消收藏" : "加入收藏"}
      disabled={c.busy}
      onClick={() =>
        void c
          .save("stars", {
            kind,
            target_id: id,
            remove: !!saved,
            previous_group: saved?.group_id,
          })
          .catch(() => {})
      }
    >
      {saved ? "★" : "☆"}
    </button>
  );
}
export function Attachment({ file }: { file?: FileEntry }) {
  return file ? (
    <a href={"/api/v1/assets/" + file.id + "/download"} download>
      {file.title} ↓
    </a>
  ) : (
    <>附件暂不可用</>
  );
}

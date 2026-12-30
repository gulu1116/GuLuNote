import { kinds, type Controls, type Entry, type FileEntry, type Filter, type Snapshot } from "./model";
import { titleOption } from "../components/options";

type Owners = Pick<Filter, "project" | "area">;

export function ownerFilters(
  data: Snapshot,
  value: Owners,
  change: (owners: Owners) => void,
  fixed?: Owners,
) {
  return (["project", "area"] as const).map((kind) => {
    const items = data[`${kind}s`];
    if (!fixed && !items.length) return null;
    return (
      <select
        key={kind}
        aria-label={(fixed ? "限定" : "所属") + kinds[kind]}
        disabled={!!fixed?.[kind]}
        value={value[kind]}
        onChange={(e) => change({ ...value, [kind]: e.target.value })}
      >
        <option value="">{"所有" + kinds[kind]}</option>
        {items.map(titleOption)}
      </select>
    );
  });
}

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
  const saved = c.star(kind, id);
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

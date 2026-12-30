import { startWrite } from "./idb";
import { local } from "./note-cache";
import { defaultPreferences, type Preferences } from "./types";

function values(p: Preferences) {
  return {
    fontSize: p.fontSize,
    readingWidth: p.readingWidth,
    footnotes: p.footnotes,
    html: p.html,
    toc: p.toc ?? false,
  };
}

type Key = keyof ReturnType<typeof values>;
export type DeviceOrigin = {
  values: ReturnType<typeof values>;
  versions: Partial<Record<Key, number>>;
};

export async function readDevice() {
  const saved = await (await local).get("state", "preferences");
  const origin: DeviceOrigin = {
    values: values({ ...defaultPreferences, ...saved }),
    versions: saved?.versions || {},
  };
  return { ...origin.values, deviceOrigin: origin };
}

export async function mergeDevice(input: Preferences, previous: Preferences) {
  const origin = input.deviceOrigin ?? {
    values: values(previous),
    versions: {} as DeviceOrigin["versions"],
  };
  const next = values(input);
  const changed = (Object.keys(next) as Key[]).filter(
    (k) => next[k] !== origin.values[k],
  );
  if (!changed.length) return [];
  // 同一事务比较逐键修订并合并，防止其他页面先改后又改回同值。
  const tx = startWrite(await local, "state");
  const stored = (await tx.store.get("preferences")) || {};
  const current = values({ ...defaultPreferences, ...stored });
  const versions: DeviceOrigin["versions"] = { ...stored.versions };
  const skipped: Key[] = [];
  const patch: Partial<ReturnType<typeof values>> = {};
  for (const key of changed) {
    const version = versions[key] ?? 0;
    if (
      version !== (origin.versions[key] ?? 0) ||
      current[key] !== origin.values[key]
    ) {
      skipped.push(key);
      continue;
    }
    Object.assign(patch, { [key]: next[key] });
    versions[key] = version + 1;
  }
  if (Object.keys(patch).length)
    await tx.store.put({ ...stored, ...patch, versions }, "preferences");
  await tx.done;
  return skipped;
}

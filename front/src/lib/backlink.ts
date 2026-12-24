export type BacklinkHit = {
  line: number;
  column: number;
  match: string;
  heading: string;
  excerpt: string;
};

export function backlinkURL(id: string, revision: string, hit: BacklinkHit) {
  return (
    "/notes/" +
    id +
    "?" +
    new URLSearchParams({
      rev: revision,
      line: String(hit.line),
      column: String(hit.column),
      highlight: hit.match,
    })
  );
}

// Resolve against the exact source revision, without searching subsequent lines.
export function backlinkRange(
  body: string,
  revision: string,
  query: URLSearchParams,
) {
  if (!query.has("column")) return undefined;
  const line = Number(query.get("line")),
    column = Number(query.get("column")),
    match = query.get("highlight");
  if (
    query.get("rev") !== revision ||
    !match ||
    !Number.isSafeInteger(line) ||
    line < 1 ||
    !Number.isSafeInteger(column) ||
    column < 0 ||
    /[\r\n]/.test(match)
  )
    return null;
  let start = 0;
  const breaks = /\r\n|[\n\r]/g;
  for (let i = 1; i < line; i++) {
    if (!breaks.exec(body)) return null;
    start = breaks.lastIndex;
  }
  const end = breaks.exec(body)?.index ?? body.length;
  const from = start + column,
    to = from + match.length;
  return to <= end && body.slice(from, to) === match ? { from, to } : null;
}

"""笔记只保留可移动的引用标记。读日记和导出时以捕捉 ID 投影原文。"""

from collections import Counter, defaultdict
from datetime import UTC
from zoneinfo import ZoneInfo
import re

from sqlalchemy import delete, select, tuple_, update
from app.core.errors import require
from app.core.types import digest, uid
from app.modules.notes import service as notes, read as note_read
from app.modules.notes.commands import NoteDraft
from app.modules.notes.document_parser import heading_at, matching_links, parser, replace_ranges
from app.modules.notes.schema import notes as nt
from . import access
from .schema import captures as c, capture_entries as e, period_bindings as p


def binding(conn, lid, day, kind="day"):
    return conn.execute(select(p).where(
        p.c.library_id == lid, p.c.kind == kind, p.c.day_key == day,
    )).mappings().first()


def _entries(conn, lid, rows, *, replaced=False):
    # A new capture can have an orphan entry. Replacing a diary may delete an existing one.
    if replaced or "block_id" not in rows[0]:
        ids = [row["capture_id"] for row in rows]
        rows = conn.execute(select(e.c.capture_id, e.c.note_id, e.c.block_id).where(
            e.c.library_id == lid, e.c.capture_id.in_(ids)
        )).mappings()
    return {r["capture_id"]: r for r in rows if r["block_id"] is not None}


def marker(block, kind="capture"):
    return f"#{kind}-{block}"


BLOCK = re.compile(r"#(?:capture|day)-[0-9a-f-]{36}")


def unique_markers(body):
    # Count raw occurrences, including duplicates hidden in code or longer URLs.
    counts = Counter(BLOCK.findall(body))

    def unique(url):
        return (counts[url] if BLOCK.fullmatch(url) else body.count(url)) == 1

    return unique


def locator(body):
    """Parse one immutable diary only once. Duplicates or links inside code remain invalid."""
    unique = unique_markers(body)
    links = None

    def located(block, kind="capture"):
        nonlocal links
        url = marker(block, kind)
        if not unique(url):
            return False
        if links is None:
            links = {child.attrGet("href") for token in parser.parse(body)
                     for child in token.children or () if child.type == "link_open"}
        return url in links

    return located


def day_notes(lid, condition, *columns):
    # Start at the requested days. A derived table here materializes every active note.
    query = select(p.c.day_key, p.c.block_id, nt.c.id, nt.c.revision, *columns).select_from(p).where(
        p.c.library_id == lid, p.c.kind == "day", condition
    )
    return note_read.with_folder_status(query, lid, active_for=p.c.note_id)


def day_header(conn, lid, condition):
    note = conn.execute(day_notes(lid, condition)).first()
    if not note:
        return dict(note_id=None)
    if not note.folder or note.blocked:
        return dict(note_id=None, projection_state="trashed")
    return dict(note_id=note.id, day_key=str(note.day_key), revision=str(note.revision))


PENDING = dict(projection_state="pending", note_id=None, block_id=None, note_revision=None)


def _day_states(conn, lid, keys, boundary):
    if boundary:
        key, state = boundary.popitem()
        if key in keys:
            keys.remove(key)
            yield key, state
    if keys:
        query = day_notes(lid, p.c.day_key.in_(keys), nt.c.markdown)
        with conn.execute(query.execution_options(yield_per=8)) as days:
            for note in days:
                if not note.folder or note.blocked:
                    yield note.day_key, (dict(projection_state="trashed"), None)
                    continue
                common = dict(note_id=note.id, note_revision=str(note.revision))
                located = locator(note.markdown)
                if not located(note.block_id, "day"):
                    common["projection_state"] = "missing_block"
                    located = None
                yield note.day_key, (common, located)


def projections(conn, lid, rows, boundary=None):
    if not rows:
        return {}
    last = rows[-1]["day_key"]
    by_day = defaultdict(list)
    result = {}
    for row in rows:
        cid = row["capture_id"]
        by_day[row["day_key"]].append(cid)
        result[cid] = PENDING.copy()
    items = _entries(conn, lid, rows)
    for day, (common, located) in _day_states(conn, lid, set(by_day), boundary):
        if boundary is not None and day == last:
            boundary[day] = common, located
        for cid in by_day[day]:
            result[cid].update(common)
            item = items.get(cid)
            if located and item:
                valid = item["note_id"] == common["note_id"] and located(item["block_id"])
                result[cid].update(block_id=item["block_id"],
                                   projection_state="attached" if valid else "missing_entry")
    if boundary is not None and not boundary:
        boundary[last] = {}, None
    return result


def save_body(tx, note, body):
    """仅供已在同一库头锁内校验的受管差量与转化命令调用。"""
    _, receipt = notes.save(tx, note, body, client_seq=str(note["revision"] + 1))
    return receipt


def summary_line(kind, title):
    # 标题里的链接、待办和 Markdown 命令均作为普通文字写入。
    text = re.sub(r"([^\w\s])", r"\\\1", " ".join(title.split()))
    return f"- {kind} · {text}"


def summary_block(title, lines, empty):
    return title + "\n\n" + ("\n".join(lines) or empty) + "\n\n---"


def intact_summary(body, title, previous_hash):
    """Only an unchanged, unique section outside code is safe to replace."""
    if body.count(title) != 1:
        return None
    match = re.search(rf"^{re.escape(title)}\n\n.*?\n\n---$", body, re.M | re.S)
    if match and digest(match[0]) == previous_hash:
        if not match.start() or heading_at(body, match.start()):
            return match


def write_summary(tx, note, text, match):
    body = note["markdown"]
    if match:
        if match[0] == text:
            return
        body = body[:match.start()] + text + body[match.end():]
    else:
        body += "\n\n" + text + "\n"
    save_body(tx, {col.name: note[col.name] for col in nt.c}, body)


def heading(block):
    return f"## [快速捕捉]({marker(block, 'day')})"


def open_day(tx, day):
    bound = binding(tx.conn, tx.lid, day)
    if not bound:
        return _create_day(tx, day)["note_id"]
    note_read.require_notes(tx.conn, tx.lid, bound["note_id"])
    return bound["note_id"]


def edit_day(tx, day, *, create=True, replace=False):
    bound = binding(tx.conn, tx.lid, day)
    if bound and replace:
        old = tx.conn.scalar(select(nt.c.state).where(
            nt.c.id == bound["note_id"], nt.c.library_id == tx.lid))
        require(old == "trashed", "REVISION_CONFLICT", "Recheck the original diary")
        tx.conn.execute(delete(e).where(e.c.library_id == tx.lid, e.c.note_id == bound["note_id"]))
        tx.conn.execute(delete(p).where(p.c.library_id == tx.lid, p.c.note_id == bound["note_id"]))
        bound = None
    if not bound and not create:
        return None
    bound = bound or _create_day(tx, day)
    return bound, note_read.get(tx.conn, tx.lid, bound["note_id"])


def create_binding(tx, kind, day, block, *, title, markdown):
    note = notes.create(tx, NoteDraft(title=title, markdown=markdown))
    bound = dict(library_id=tx.lid, kind=kind, day_key=day, note_id=note["id"],
                 block_id=block, revision=1)
    tx.conn.execute(p.insert().values(**bound))
    return bound


def _create_day(tx, day):
    block = uid()
    bound = create_binding(tx, "day", day, block, title=day.isoformat(), markdown=heading(block) + "\n")
    tx.event("period", block, "bind", None, 1, delta={"note_id": bound["note_id"], "day": str(day)})
    tx.change("period", block, 1)
    return bound


def remove_link(tx, info, *, broken_only=False):
    """Use the entry checked before this command changed either diary."""
    if broken_only:
        require(info["projection_state"] != "attached", "REVISION_CONFLICT", "Entry is still valid")
    else:
        require(info["projection_state"] == "attached", "CHECK_SOURCE", "Check the original entry")
        note = note_read.get(tx.conn, tx.lid, info["note_id"])
        lines = note["markdown"].splitlines(keepends=True)
        anchor = marker(info["block_id"])
        for i, line in enumerate(lines):
            if anchor in line:
                require(re.fullmatch(r"\[速记\]\(" + re.escape(anchor) + r"\)", line.strip()),
                        "CHECK_SOURCE", "Check the original entry")
                del lines[i]
                break
        save_body(tx, note, "".join(lines))
    tx.conn.execute(delete(e).where(e.c.library_id == tx.lid, e.c.capture_id == info["capture_id"]))


def attach(tx, row, repair=None):
    bound, note = edit_day(tx, row["day_key"], replace=repair == "replace")
    body = note["markdown"]
    block = bound["block_id"]
    located = locator(body)
    section = located(block, "day")
    if not section:
        require(repair == "repair" and marker(block, "day") not in body,
                "CHECK_SOURCE", "Check the capture section")
        body += "\n\n" + heading(block) + "\n"
        located = locator(body)
    cid = row["capture_id"]
    item = _entries(tx.conn, tx.lid, [row], replaced=repair == "replace").get(cid)
    if item:
        item = dict(note_id=item["note_id"], block_id=item["block_id"])
    if not item or not located(item["block_id"]):
        if item:
            require(repair == "repair" and marker(item["block_id"]) not in body,
                    "CHECK_SOURCE", "Check the original entry")
        else:
            item = dict(note_id=note["id"], block_id=uid())
            tx.conn.execute(e.insert().values(library_id=tx.lid, capture_id=cid, revision=1, **item))
        # 锚点只包含标识，按时刻和 ID 在读时排序。
        body += f"\n[速记]({marker(item['block_id'])})\n"
    elif section and item["note_id"] == note["id"]:
        return item  # A pre-existing entry was already intact.
    save_body(tx, note, body)
    tx.conn.execute(update(p).where(p.c.library_id == tx.lid, p.c.block_id == block)
                    .values(revision=bound["revision"] + 1))
    tx.change("period", block, bound["revision"] + 1)
    tx.event("period", block, "attach", bound["revision"], bound["revision"] + 1,
             delta={"capture_id": cid})
    return item


def entries(lid, condition, *columns):
    return access.with_entries(lid, *columns).where(condition, c.c.trashed_at.is_(None)).order_by(
        c.c.captured_at, c.c.capture_id
    )


ENTRY = re.compile(r"\[速记\]\(#capture-([^\s)]+)\)")
SOURCE = re.compile(r"\[(\d\d:\d\d)\]\(#capture-source-([0-9a-f-]{36})\)")


def expand_diaries(conn, lid, snapshots):
    """Expand real, unique links only in their own detached export copy."""
    group, size = [], 0
    for note in snapshots:
        body = note["markdown"]
        count = body.count("[速记](#capture-")
        if not count:
            continue
        # Flush before parsing another large diary. Never split a single note.
        if group and (len(group) == 32 or size + count > 96):
            _expand_group(conn, lid, group)
            group, size = [], 0
        unique = unique_markers(body)
        # Keep old short ASCII keys. Ignore non-keys, duplicates and examples in code.
        spans = {m[1]: (a, b) for a, b, m in matching_links(body, ENTRY)
                 if len(m[1]) <= 36 and m[1].isascii() and unique(marker(m[1]))}
        if spans:
            group.append((note, spans))
            size += len(spans)
        del spans  # Only the group should keep offsets alive during the next parse.
    if group:
        _expand_group(conn, lid, group)


def _expand_group(conn, lid, group):
    if len(group) == 1:
        note, spans = group[0]
        match = (e.c.note_id == note["id"]) & e.c.block_id.in_(spans)
    else:
        match = tuple_(e.c.note_id, e.c.block_id).in_(
            (note["id"], key) for note, spans in group for key in spans)
    query = entries(lid, match, e.c.note_id, c.c.capture_id, c.c.body, c.c.captured_at, c.c.timezone)
    values = defaultdict(dict)
    with conn.execute(query.execution_options(yield_per=16)) as rows:
        for row in rows:
            stamp = row.captured_at.replace(tzinfo=UTC).astimezone(ZoneInfo(row.timezone))
            values[row.note_id][row.block_id] = f"[{stamp:%H:%M}](#capture-source-{row.capture_id}) {row.body}"
    for note, spans in group:
        if expanded := values.get(note["id"]):
            note["markdown"] = replace_ranges(note["markdown"], (
                (*span, expanded[key]) for key, span in spans.items() if key in expanded
            ))


def import_markdown(conn, lid, markdown):
    # 交换包中的来源只能识别为同库有效原件的只读链接，不能认领日键或写回。
    if "#capture-source-" not in markdown:
        return markdown
    links = list(matching_links(markdown, SOURCE))
    active = access.readable_ids(conn, lid, {match[2] for _, _, match in links})
    return replace_ranges(markdown, (
        (start, end, match[1]) for start, end, match in links if match[2] not in active
    ))

from markdown_it import MarkdownIt
from markdown_it.rules_inline import link, autolink
from uuid import UUID
from hashlib import sha256

parser = MarkdownIt("commonmark", {"html": False})


def parse(markdown):
    note_ids = set()
    asset_ids = set()
    blocks = []
    lines = markdown.splitlines(keepends=True)
    positions = [0]
    for line in lines:
        positions.append(positions[-1] + len(line))
    counts = {}
    for token in parser.parse(markdown):
        if token.map and token.type in {"inline", "fence", "code_block"}:
            start, end = map(lambda x: positions[x], token.map)
            raw = markdown[start:end]
            h = sha256(raw.encode()).hexdigest()[:16]
            count = counts.get(h, 0)
            counts[h] = count + 1
            blocks.append(
                dict(
                    anchor=f"{token.type}:{h}:{count}",
                    raw_excerpt=raw,
                    source_start=start,
                    source_end=end,
                )
            )
        for child in token.children or []:
            if child.type not in {"link_open", "image"}:
                continue
            url = child.attrGet("href") or child.attrGet("src") or ""
            kind, sep, id = url.partition(":")
            if sep and kind in {"note", "asset"}:
                try:
                    if str(UUID(id)) == id:
                        (note_ids if kind == "note" else asset_ids).add(id)
                except ValueError:
                    pass
    return note_ids, asset_ids, blocks


def located(rule):
    def parse_link(state, silent):
        # Capture the parser's consumed source, including reference and auto links.
        start, first = state.pos, len(state.tokens)
        ok = rule(state, silent)
        if ok and not silent:
            for token in state.tokens[first:]:
                if token.type == "link_open":
                    token.meta["span"] = start, state.pos
                    break
        return ok

    return parse_link


locator = MarkdownIt("commonmark", {"html": False})
locator.inline.ruler.at("link", located(link))
locator.inline.ruler.at("autolink", located(autolink))


def locations(markdown, target):
    """Locate real links at their source lines. Columns use browser UTF-16 offsets."""
    heading, result = "", []
    lines = markdown.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    tokens = locator.parse(markdown)
    for i, token in enumerate(tokens):
        if token.type != "inline" or not token.map:
            continue
        if i and tokens[i-1].type == "heading_open":
            heading = token.content
        fragments = token.content.split("\n")
        part, line_start, measured, units = 0, 0, 0, 0
        base = None
        for child in token.children or []:
            if child.type != "link_open" or child.attrGet("href") != "note:"+target:
                continue
            start, end = child.meta["span"]
            while line_start + len(fragments[part]) < start:
                line_start += len(fragments[part]) + 1
                part += 1
                base, measured, units = None, 0, 0
            index = token.map[0] + part
            raw = lines[index]
            # Inline parsing removes block quotes, list markers and indentation.
            if base is None:
                base = raw.rfind(fragments[part])
            offset = start - line_start + max(base, 0)
            match = token.content[start:min(end, start+140)].split("\n", 1)[0]
            units += len(raw[measured:offset].encode("utf-16-le")) // 2
            measured = offset
            column = units if base >= 0 else -1
            left = max(0, offset - 60)
            result.append(dict(line=index+1, column=column, heading=heading, count=1,
                               match=match, excerpt=raw[left:left+240]))
    return result

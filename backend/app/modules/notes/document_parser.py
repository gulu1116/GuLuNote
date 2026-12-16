from markdown_it import MarkdownIt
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


def locations(markdown, target):
    """以 Markdown 解析位置回源，不搜索代码、转义或未使用的定义。"""
    heading = ""
    result = []
    tokens = parser.parse(markdown)
    for i, token in enumerate(tokens):
        if token.type != "inline" or not token.map:
            continue
        if i and tokens[i-1].type == "heading_open":
            heading = token.content
        count = sum(child.type == "link_open" and child.attrGet("href") == "note:"+target
                    for child in token.children or [])
        if count:
            result.append(dict(line=token.map[0]+1, heading=heading, count=count,
                               excerpt=token.content[:240]))
    return result

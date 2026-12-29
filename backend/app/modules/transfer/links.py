"""Replace inline Markdown destinations without reserializing the source document.

Inline and reference destinations are replaced while titles, code and line endings stay intact.
"""

import posixpath
import re
from urllib.parse import quote, unquote, urlsplit
from markdown_it import MarkdownIt
from markdown_it.rules_block import reference
from markdown_it.rules_inline import image, link
from app.core.errors import require
from app.modules.notes.document_parser import has_link_markup, link_url, link_urls, located


parser = MarkdownIt("commonmark", {"store_labels": True, "inline_definitions": True})
SPACE = re.compile(r"[ \t\n]*")


def _destination(source, offset):
    start = SPACE.match(source, offset).end()
    result = parser.helpers.parseLinkDestination(source, start, len(source))
    if not result.ok:  # Empty destination, e.g. ![]()
        return start, start
    bracket = source[start] == "<"
    return start + bracket, result.pos - bracket


def _inline(state, token, start):
    if "label" in token.meta:
        return  # Reference links use the definition below.
    end = state.src.find("](", start, state.pos)
    if state.src.find("](", end + 2, state.pos) >= 0:
        # Nested images, code inside the label or a link inside the title.
        end = (start + 2 + len(token.content) if token.type == "image"
               else state.md.helpers.parseLinkLabel(state, start, True))
    offset, stop = end + 2, state.pos - 1
    token.meta["destination"] = ((offset, stop) if state.src[offset:stop] == link_url(token)
                                 else _destination(state.src, offset))


def _definition(state, start, end, silent):
    ok = reference(state, start, end, silent)
    if ok and not silent:
        token = state.tokens[-1]
        if state.env["references"][token.meta["id"]]["map"] == token.map:
            token.content = state.getLines(start, state.line, state.blkIndent, False).strip()
            token.meta["destination"] = _destination(token.content, len(token.meta["label"]) + 3)
    return ok


parser.inline.ruler.at("link", located(link, _inline))
parser.inline.ruler.at("image", located(image, _inline))
parser.block.ruler.at("reference", _definition)


def _targets(block):
    if "destination" in block.meta:
        yield block.meta["destination"], block.meta["url"]
    for token in block.children or ():
        if "destination" in token.meta:
            yield token.meta["destination"], link_url(token)


def _edits(markdown, blocks, replacements):
    offsets = [0, *(m.end() for m in re.finditer(r"\r\n?|\n", markdown)), len(markdown)]
    for block in blocks:
        if block.type not in {"inline", "definition"}:
            continue
        targets = [(span, url) for span, url in _targets(block) if url in replacements]
        if not targets:
            continue
        # CommonMark normalizes newlines and strips list/quote prefixes and indentation.
        # Recover each original line independently. Nested images precede their parent URL.
        line = start = 0
        fragments = block.content.split("\n")
        first, stop = block.map
        # Leading Unicode whitespace lines can vanish when the block is stripped.
        while first + len(fragments) < stop:
            raw = markdown[offsets[first]:offsets[first+1]].replace("\0", "\ufffd")
            if raw.rstrip().endswith(fragments[0].rstrip()):
                break
            first += 1
        base = None
        targets.sort()
        for (a, b), url in targets:
            while start + len(fragments[line]) < a:
                start += len(fragments[line]) + 1
                line += 1
                base = None
            if base is None:
                fragment = fragments[line].lstrip(" \t")
                i = first + line
                raw = markdown[offsets[i]:offsets[i+1]].replace("\0", "\ufffd")
                column = raw.rfind(fragment)
                if column < 0:
                    continue
                base = offsets[i] + column - (len(fragments[line]) - len(fragment)) - start
            if b <= start + len(fragments[line]):
                yield base + a, base + b, url


def local_links(markdown, path):
    """Resolve relative destinations independently during preview and commit."""
    links = {}
    blocks = parser.parse(markdown) if has_link_markup(markdown) else ()
    for block in blocks:
        for url in link_urls(block):
            if url in links:
                continue
            parsed = urlsplit(url or "")
            if parsed.scheme or parsed.netloc or not parsed.path or parsed.path.startswith("/"):
                continue
            target = posixpath.normpath(posixpath.join(posixpath.dirname(path), unquote(parsed.path)))
            require(not target.startswith("../"), "INVALID_ARCHIVE", "引用越出包范围", 422)
            links[url] = target
    return links, blocks


def rewrite(markdown, replacements, *, relative_to=None, parsed=None):
    if not replacements or ("](" not in markdown and "]:" not in markdown):
        return markdown

    blocks = parser.parse(markdown) if parsed is None else parsed
    pieces, paths = [], {}
    end = 0
    for start, stop, url in _edits(markdown, blocks, replacements):
        target = replacements[url]
        if relative_to is not None and target != "#asset-not-included":
            if url not in paths:
                paths[url] = quote(posixpath.relpath(target, relative_to), safe="/")
            target = paths[url]
        pieces.extend((markdown[end:start], target))
        end = stop
    if not pieces:
        return markdown
    pieces.append(markdown[end:])
    return "".join(pieces)

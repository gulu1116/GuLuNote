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
from app.modules.notes.document_parser import has_link_markup, link_urls


parser = MarkdownIt("commonmark", {"store_labels": True, "inline_definitions": True})
SPACE = re.compile(r"[ \t\n]*")


def _destination(source, offset):
    start = SPACE.match(source, offset).end()
    result = parser.helpers.parseLinkDestination(source, start, len(source))
    if not result.ok:  # Empty destination, e.g. ![]()
        return start, start
    bracket = source[start] == "<"
    return start + bracket, result.pos - bracket


def _located(rule):
    def capture(state, silent):
        start, first = state.pos, len(state.tokens)
        ok = rule(state, silent)
        if ok and not silent:
            for token in state.tokens[first:]:
                if token.type not in {"link_open", "image"}:
                    continue
                if "label" not in token.meta:  # Reference links use the definition below.
                    end = (start + 2 + len(token.content) if token.type == "image"
                           else state.md.helpers.parseLinkLabel(state, start, True))
                    token.meta["destination"] = _destination(state.src, end + 2)
                break
        return ok

    return capture


def _definition(state, start, end, silent):
    ok = reference(state, start, end, silent)
    if ok and not silent:
        token = state.tokens[-1]
        token.content = state.getLines(start, state.line, state.blkIndent, False).strip()
        token.meta["destination"] = _destination(token.content, len(token.meta["label"]) + 3)
    return ok


parser.inline.ruler.at("link", _located(link))
parser.inline.ruler.at("image", _located(image))
parser.block.ruler.at("reference", _definition)


def _targets(block, references):
    if block.type == "definition":
        if references[block.meta["id"]]["map"] == block.map:
            yield block.meta["destination"], block.meta["url"]
    elif block.type == "inline":
        for token in block.children or ():
            if "destination" in token.meta:
                yield token.meta["destination"], token.attrGet("href") or token.attrGet("src")


def _edits(markdown, blocks, references, replacements):
    offsets = [0, *(m.end() for m in re.finditer(r"\r\n?|\n", markdown)), len(markdown)]
    for block in blocks:
        targets = [(span, url) for span, url in _targets(block, references) if url in replacements]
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
        for (a, b), url in sorted(targets):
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


def _parse(markdown):
    env = {}
    blocks = parser.parse(markdown, env) if has_link_markup(markdown) else ()
    return blocks, env.get("references", {})


def local_links(markdown, path):
    """Resolve relative destinations independently during preview and commit."""
    links = {}
    blocks, references = _parse(markdown)
    for block in blocks:
        for url in link_urls(block):
            parsed = urlsplit(url or "")
            if parsed.scheme or parsed.netloc or not parsed.path or parsed.path.startswith("/"):
                continue
            target = posixpath.normpath(posixpath.join(posixpath.dirname(path), unquote(parsed.path)))
            require(not target.startswith("../"), "INVALID_ARCHIVE", "引用越出包范围", 422)
            links[url] = target
    return links, (blocks, references)


def rewrite(markdown, replacements, *, relative_to=None, parsed=None):
    if not replacements or ("](" not in markdown and "]:" not in markdown):
        return markdown

    def destination(url):
        target = replacements[url]
        if relative_to is None or target == "#asset-not-included":
            return target
        return quote(posixpath.relpath(target, relative_to), safe="/")

    blocks, references = parsed if parsed is not None else _parse(markdown)
    edits = [(a, b, destination(url)) for a, b, url in _edits(markdown, blocks, references, replacements)]
    pieces = []
    end = len(markdown)
    for start, stop, value in sorted(set(edits), reverse=True):
        if stop <= end:
            pieces.append(markdown[stop:end])
        else:
            # Different URL spellings can target the same span. Preserve right-to-left edits.
            pieces = ["".join(reversed(pieces))[stop - end:]]
        pieces.append(value)
        end = start
    pieces.append(markdown[:end])
    return "".join(reversed(pieces))

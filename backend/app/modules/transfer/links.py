"""Replace inline Markdown destinations without reserializing the source document.

Inline and reference destinations are replaced while titles, code and line endings stay intact.
"""

from bisect import bisect_right
from itertools import accumulate
import posixpath
import re
import string
from urllib.parse import quote, unquote, urlsplit
from markdown_it import MarkdownIt
from app.core.errors import require
from app.modules.notes.document_parser import has_link_markup, link_urls


parser = MarkdownIt("commonmark")
# A span closes only at a run of the same length, also across line breaks.
CODE = re.compile(r"(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)", re.S)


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

    offsets = list(accumulate(map(len, markdown.splitlines(keepends=True)), initial=0))
    edits = []
    blocks, references = parsed if parsed is not None else _parse(markdown)
    for reference in references.values():
        if reference["href"] not in replacements:
            continue
        start, end = (offsets[i] for i in reference["map"])
        source = markdown[start:end]
        match = re.match(
            r"[ \t]{0,3}\[(?:\\.|[^\]\\])+\]:[ \t\r\n]*(?:<([^>\r\n]*)>|((?:\\.|[^\s\\])+))", source
        )
        if match:
            group = 1 if match[1] is not None else 2
            edits.append((start + match.start(group), start + match.end(group), destination(reference["href"])))
    for block in blocks:
        if block.type != "inline" or not block.map:
            continue
        allowed = {url for url in link_urls(block) if url in replacements}
        if not allowed:
            continue
        start, end = (offsets[i] for i in block.map)
        source = markdown[start:end]
        spans = [pos for run in CODE.finditer(source) for pos in run.span()]
        for old in allowed:
            for spelling in {old, unquote(old)}:
                escaped = "".join(
                    (r"(?:\\)?" if c in string.punctuation else "") + re.escape(c) for c in spelling
                )
                pattern = re.compile(r"\]\([ \t\r\n]*(<?)(" + escaped + r")(>?)(?=[ \t\r\n]|\))")
                for m in pattern.finditer(source):
                    if bool(m[1]) != bool(m[3]) or bisect_right(spans, m.start()) % 2:
                        continue
                    edits.append((start + m.start(2), start + m.end(2), destination(old)))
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

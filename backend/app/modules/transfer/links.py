"""Replace inline Markdown destinations without reserializing the source document.

Inline and reference destinations are replaced while titles, code and line endings stay intact.
"""

import posixpath
import re
import string
from urllib.parse import quote, unquote, urlsplit
from markdown_it import MarkdownIt
from app.core.errors import require


parser = MarkdownIt("commonmark")


def local_links(markdown, path):
    """Resolve relative destinations independently during preview and commit."""
    links = {}
    for token in parser.parse(markdown):
        for child in token.children or ():
            if child.type not in {"link_open", "image"}:
                continue
            url = child.attrGet("src") or child.attrGet("href") or ""
            parsed = urlsplit(url)
            if parsed.scheme or parsed.netloc or not parsed.path or parsed.path.startswith("/"):
                continue
            target = posixpath.normpath(posixpath.join(posixpath.dirname(path), unquote(parsed.path)))
            require(not target.startswith("../"), "INVALID_ARCHIVE", "引用越出包范围", 422)
            links[url] = target
    return links


def rewrite(markdown, replacements, *, relative_to=None):
    if not replacements:
        return markdown

    def destination(url):
        target = replacements[url]
        if relative_to is None or target == "#asset-not-included":
            return target
        return quote(posixpath.relpath(target, relative_to), safe="/")

    lines = markdown.splitlines(keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))
    edits = []
    env = {}
    blocks = parser.parse(markdown, env)
    for reference in env.get("references", {}).values():
        if reference["href"] not in replacements:
            continue
        start, end = (offsets[i] for i in reference["map"])
        source = markdown[start:end]
        match = re.match(
            r"[ \t]{0,3}\[(?:\\.|[^\]\\])+\]:[ \t\r\n]*(?:<([^>\r\n]*)>|((?:\\.|[^\s\\])+))", source
        )
        if match:
            group = 1 if match[1] is not None else 2
            edits.append(
                (
                    start + match.start(group),
                    start + match.end(group),
                    destination(reference["href"]),
                )
            )
    for block in blocks:
        if block.type != "inline" or not block.map:
            continue
        allowed = {
            t.attrGet("href") or t.attrGet("src")
            for t in block.children or []
            if t.type in {"link_open", "image"}
        }
        start, end = (offsets[i] for i in block.map)
        source = markdown[start:end]
        # Exact matched backtick runs, including multiline code spans.
        code = []
        pos = 0
        while pos < len(source):
            opening = re.search(r"`+", source[pos:])
            if not opening:
                break
            a, b = pos + opening.start(), pos + opening.end()
            closing = re.search(r"(?<!`)" + "`" * (b - a) + r"(?!`)", source[b:])
            if closing:
                last = b + closing.end()
                code.append((a, last))
                pos = last
            else:
                pos = b
        for old in allowed & replacements.keys():
            for spelling in {old, unquote(old)}:
                escaped = "".join(
                    (r"(?:\\)?" if c in string.punctuation else "") + re.escape(c) for c in spelling
                )
                pattern = re.compile(r"\]\([ \t\r\n]*(<?)(" + escaped + r")(>?)(?=[ \t\r\n]|\))")
                for m in pattern.finditer(source):
                    if bool(m[1]) != bool(m[3]) or any(a <= m.start() < b for a, b in code):
                        continue
                    edits.append((start + m.start(2), start + m.end(2), destination(old)))
    for a, b, value in sorted(set(edits), reverse=True):
        markdown = markdown[:a] + value + markdown[b:]
    return markdown

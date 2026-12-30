import re
from dataclasses import dataclass
from functools import cached_property
from markdown_it import MarkdownIt
from markdown_it.rules_inline import link, autolink
from typing import NamedTuple
from uuid import UUID
from app.core.types import digest

parser = MarkdownIt("commonmark", {"html": False})


def heading_at(markdown, offset):
    # Markdown normalizes CR, LF and CRLF before assigning source lines.
    line = markdown.count("\n", 0, offset)
    if markdown.find("\r", 0, offset) >= 0:
        line += markdown.count("\r", 0, offset) - markdown.count("\r\n", 0, offset)
    return any(t.type == "heading_open" and t.map[0] == line for t in parser.parse(markdown))


CHECKBOX = re.compile(r"\[([ xX])\](?:[ \t]+|$)")
BOX = re.compile(r"^((?:[ \t]*>[ \t]*)*[ \t]*(?:(?:[-*+]|\d+[.)])[ \t]+)?)" + CHECKBOX.pattern + "(.*)")
TEMPLATES = {"模板", "模板示例", "模板示范", "Templates", "Template"}


def has_checkboxes(markdown):
    return "[ ]" in markdown or "[x]" in markdown or "[X]" in markdown


def checkboxes(markdown, tokens=None):
    if tokens is None:
        if not has_checkboxes(markdown):
            return
        tokens = parser.parse(markdown)
    lines = markdown.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    heading = ""
    template_level = 0
    for i, token in enumerate(tokens):
        if token.type != "inline" or not token.map:
            continue
        if i and tokens[i - 1].type == "heading_open":
            level = int(tokens[i - 1].tag[1])
            heading = token.content
            if template_level >= level:
                template_level = 0
            if heading in TEMPLATES:
                template_level = template_level or level
            continue
        if template_level or "[" not in token.content:
            continue
        first, fragments = source_fragments(token, lines.__getitem__)
        multiline_code = len(fragments) > 1 and "`" in token.content and any(
            child.type == "code_inline" for child in token.children or ()
        )
        for offset, fragment in enumerate(fragments):
            if not CHECKBOX.match(fragment):
                continue
            pos = first + offset
            raw = lines[pos]
            match = BOX.match(raw)
            if not match or not match[1].strip():
                continue
            if offset and (multiline_code or ">" not in match[1]):
                continue
            text = match[3]
            yield dict(position=pos, heading=heading, excerpt=text,
                       checked=match[2] != " ", line_hash=digest([match[1], heading, text]))


def has_link_markup(text):
    # Includes images, reference links, autolinks and checklist markers.
    return "[" in text or "<" in text


def link_url(token):
    return token.attrGet("href") or token.attrGet("src")


def link_urls(block):
    for token in block.children or ():
        if token.type in {"link_open", "image"}:
            yield link_url(token)


class Document(NamedTuple):
    note_ids: set[str]
    asset_ids: set[str]
    todos: list[dict] | None  # No index update when disabled. An empty list removes old rows.


# 连续的中日韩文字按字符计，其他匹配只计一词（包括 API 2 等编号）。
WORDS = re.compile(
    r"([\u3400-\u9fff\uf900-\ufaff\U00020000-\U000323af\u3040-\u30ff\uac00-\ud7a3]+)|[A-Za-zÀ-ÖØ-öø-ÿ]+[0-9]*(?:[ \t]+[0-9]+)?|[0-9]+"
)
URL = re.compile(r"https?://[^\s<>]+", re.I)
# Skip parsing only for a single line without block openers, escapes or inline markup.
PLAIN_LINE = re.compile(r"(?![\s\d>#+~-])[^\\\x00\r\n`*_&<\[]+")


def count_parts(parts):
    return sum(
        match.end() - match.start() if match.lastindex else 1
        for content in parts
        for match in WORDS.finditer(URL.sub(" ", content))
    )


@dataclass(frozen=True)
class Markdown:
    """One source, parsed lazily for the duration of a single edit."""

    source: str

    @cached_property
    def tokens(self):
        return parser.parse(self.source)

    def word_parts(self):
        if PLAIN_LINE.fullmatch(self.source):
            yield self.source
            return
        for token in self.tokens:
            if token.type == "inline":
                for part in token.children or ():
                    if part.type in ("text", "code_inline"):
                        yield part.content

    @cached_property
    def words(self):
        return count_parts(self.word_parts())

    @cached_property
    def links(self):
        note_ids = set()
        asset_ids = set()
        for token in self.tokens:
            for url in link_urls(token):
                kind, sep, id = (url or "").partition(":")
                if sep and kind in {"note", "asset"}:
                    ids = note_ids if kind == "note" else asset_ids
                    try:
                        if id not in ids and str(UUID(id)) == id:
                            ids.add(id)
                    except ValueError:
                        pass
        return note_ids, asset_ids

    def _asset_markup(self):
        # Character references can encode any part of the scheme, including the colon.
        return "asset" in self.source or "&" in self.source

    def document(self, *, with_todos=False):
        todos = [] if with_todos else None
        if not has_link_markup(self.source):
            return Document(set(), set(), todos)
        notes, assets = self.links if "note" in self.source or self._asset_markup() else (set(), set())
        if with_todos and has_checkboxes(self.source):
            todos = list(checkboxes(self.source, self.tokens))
        return Document(notes, assets, todos)

    @property
    def assets(self):
        return self.links[1] if self._asset_markup() and has_link_markup(self.source) else set()


def parse(markdown):
    return Markdown(markdown).document()


def linked_assets(markdown):
    return Markdown(markdown).assets


def located(rule, mark=None):
    def parse_link(state, silent):
        # MarkdownIt flushes pending text before the opening link/image token.
        start, first = state.pos, len(state.tokens)
        ok = rule(state, silent)
        if ok and not silent:
            token = state.tokens[first]
            if token.type == "text":
                token = state.tokens[first + 1]
            if mark is None:
                token.meta["span"] = start, state.pos
            else:
                mark(state, token, start)
        return ok

    return parse_link


locator = MarkdownIt("commonmark", {"html": False})
locator.inline.ruler.at("link", located(link))
locator.inline.ruler.at("autolink", located(autolink))


def source_fragments(block, line_at):
    # CommonMark strips whitespace from the whole block, including entire lines.
    fragments = block.content.split("\n")
    first, stop = block.map
    while first + len(fragments) < stop:
        if line_at(first).replace("\0", "\ufffd").rstrip().endswith(fragments[0].rstrip()):
            break
        first += 1
    return first, fragments


def source_spans(block, line_at, spans, *, single_line=False):
    """Translate sorted token spans to raw lines and columns before UTF-16 conversion."""
    first, fragments = source_fragments(block, line_at)
    line = start = 0
    shift = None
    for (a, b), value in spans:
        while start + len(fragments[line]) < a:
            start += len(fragments[line]) + 1
            line += 1
            shift = None
        if single_line and b > start + len(fragments[line]):
            continue
        index = first + line
        if shift is None:
            # Removed list/quote markers shift right. Expanded tabs can shift left.
            fragment = fragments[line]
            text = fragment.lstrip(" \t")
            pos = line_at(index).replace("\0", "\ufffd").rfind(text)
            if pos >= 0:
                shift = pos - (len(fragment) - len(text))
        yield index, a - start + (shift or 0), b - a, shift is not None, value


exchange = MarkdownIt("commonmark")
exchange.inline.ruler.at("link", located(link))


def source_ranges(markdown, blocks, targets):
    """Map selected single-line spans to offsets in the unmodified document."""
    offsets = [0, *(m.end() for m in re.finditer(r"\r\n?|\n", markdown)), len(markdown)]

    def line_at(index):
        return markdown[offsets[index]:offsets[index+1]]

    for block in blocks:
        if block.type not in {"inline", "definition"} or not block.map:
            continue
        spans = list(targets(block))
        if not spans:
            continue
        spans.sort()  # A nested image precedes its parent URL.
        for i, column, width, aligned, value in source_spans(block, line_at, spans, single_line=True):
            if aligned:
                start = offsets[i] + column
                yield start, start + width, value


def matching_links(markdown, pattern):
    def matches(block):
        for token in block.children or ():
            span = token.meta.get("span")
            if span and (match := pattern.fullmatch(block.content, *span)):
                yield span, match

    return source_ranges(markdown, exchange.parse(markdown), matches)


def replace_ranges(markdown, edits):
    """Assemble once, without scanning text from earlier replacements."""
    pieces = []
    end = 0
    for start, stop, value in edits:
        pieces.extend((markdown[end:start], value))
        end = stop
    pieces.append(markdown[end:])
    return "".join(pieces)


def locations(markdown, target):
    """Locate real links at their source lines. Columns use browser UTF-16 offsets."""
    heading, result = "", []
    lines = markdown.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    href = "note:" + target
    tokens = locator.parse(markdown)
    for i, token in enumerate(tokens):
        if token.type != "inline" or not token.map:
            continue
        if i and tokens[i-1].type == "heading_open":
            heading = token.content
        spans = [(child.meta["span"], heading) for child in token.children or ()
                 if child.type == "link_open" and child.attrGet("href") == href]
        if not spans:
            continue
        previous = None
        for index, offset, width, aligned, section in source_spans(token, lines.__getitem__, spans):
            if previous != index:
                previous, measured, units = index, 0, 0
            raw = lines[index]
            match = raw[offset:offset + min(140, width)]
            units += len(raw[measured:offset].encode("utf-16-le")) // 2
            measured = offset
            column = units if aligned else -1
            left = max(0, offset - 60)
            result.append(dict(line=index+1, column=column, heading=section, count=1,
                               match=match, excerpt=raw[left:left+240]))
    return result

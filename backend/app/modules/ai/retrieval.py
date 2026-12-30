"""Shared lexical retrieval. Scores are ranking hints, never confidence probabilities."""

from heapq import nsmallest
from math import ceil
import re
import unicodedata

STOP = {
    "什么",
    "怎么",
    "如何",
    "这些",
    "那个",
    "这个",
    "哪些",
    "一下",
    "进行",
    "笔记",
    "资料",
    "请问",
    "我们",
    "the",
    "and",
    "with",
}
ALIASES = [
    ("数据库", "database"),
    ("超时", "timeout"),
    ("连接池", "connection pool"),
    ("缓存", "cache"),
    ("死锁", "deadlock"),
    ("备份", "backup"),
    ("恢复", "restore"),
]


# Start at whitespace to avoid testing the lookbehind at every character.
HAN_GAP = re.compile(r"\s(?<=[\u4e00-\u9fff]\s)\s*(?=[\u4e00-\u9fff])")


# One compatibility character can make NFKC recompose an entire page. Expand common
# punctuation in bulk first, then normalize across all character boundaries as usual.
_PUNCTUATION = tuple((c, unicodedata.normalize("NFKC", c)) for c in "，：！？（）；　％…")


def norm(text):
    if len(text) >= 64 and not text.isascii():
        for mark, replacement in _PUNCTUATION:
            text = text.replace(mark, replacement)
    text = unicodedata.normalize("NFKC", text)
    value = text.casefold()
    return value if value.isascii() else HAN_GAP.sub("", value)


def _tokens(text):
    for match in re.finditer(r"[a-z0-9_+#.-]+|[\u4e00-\u9fff]+", text):
        word = match[0]
        if word in STOP:
            continue
        yield word
        if "\u4e00" <= word[0] <= "\u9fff":
            for i in range(len(word) - 1):
                pair = word[i : i + 2]
                if pair not in STOP:
                    yield pair
    for group in ALIASES:
        if any(v in text for v in group):
            yield from group


def terms(text):
    values = {}
    for word in _tokens(norm(text)):
        values[word] = None
        if len(values) == 128:
            break
    return list(values)


def score(text, words):
    return _score(norm(text), words) if words else 0


def _score(value, words):
    total = 0
    for word in words:
        if not word or (first := value.find(word)) < 0:
            continue
        # Score at most three non-overlapping occurrences, even for long documents.
        width = len(word)
        second = value.find(word, first + width)
        hits = 1 if second < 0 else 2 + (value.find(word, second + width) >= 0)
        total += hits * min(width, 8)
    return total


def _weight(title, body, words):
    return _score(title, words) * 4 + _score(body, words)


def rank(row, words, body=None):
    if not words:
        return 0
    return _weight(norm(row["title"]), norm(row["markdown"] if body is None else body), words)


def related_rank(note, words):
    """Common words can span the newline. Title weight cannot."""
    title, body = norm(note["title"]), norm(note["markdown"])
    text = title + "\n" + body
    # Only the gap at the join can still have Han characters on both sides.
    if gap := HAN_GAP.match(text, len(title.rstrip())):
        text = text[:gap.start()] + text[gap.end():]
    common = [w for w in words if w in text]
    return (_weight(title, body, common) if len(common) >= 2 else 0), common


def best_notes(rows, words, limit, include_unmatched):
    def scored():
        for n in rows:
            weight = rank(n, words)
            if weight or include_unmatched:
                yield -weight, -n["updated_at"].timestamp(), n["id"], n

    return [n for *_, n in nsmallest(limit, scored())]


def excerpt(text, words, limit=6000):
    """Select multiple relevant windows, retaining their order and showing omissions."""
    if len(text) <= limit:
        return text
    if limit <= 0:
        return ""
    size = min(1400, limit)
    if not words:
        return text[:size]
    step = max(1, size - 150)
    # Starts are already a full step apart. Keep enough scores to fill the
    # budget with full windows, plus every possibly shorter window at the end.
    count = ceil(limit / size) + ceil(size / step)
    scores = ((-score(text[i : i + size], words), i) for i in range(0, len(text), step))
    separator = "\n[…]\n"
    selected, room = [], limit
    for weight, start in nsmallest(count, scores):
        if room <= 0 or (selected and not weight):
            break
        part = text[start : start + min(room, size)]
        selected.append((start, part))
        room -= len(part) + len(separator)
    return separator.join(part for _, part in sorted(selected))

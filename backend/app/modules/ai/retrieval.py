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


def norm(text):
    value = unicodedata.normalize("NFKC", text).casefold()
    return re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", value)


def terms(text):
    text = norm(text)
    words = re.findall(r"[a-z0-9_+#.-]+|[\u4e00-\u9fff]+", text)
    values = []
    for word in words:
        if word in STOP:
            continue
        values.append(word)
        if any("\u4e00" <= c <= "\u9fff" for c in word):
            values.extend(
                word[i : i + 2] for i in range(len(word) - 1) if word[i : i + 2] not in STOP
            )
    for group in ALIASES:
        if any(v in text for v in group):
            values.extend(group)
    return list(dict.fromkeys(values))[:128]


def score(text, words):
    value = norm(text)
    return sum(min(3, value.count(w)) * min(len(w), 8) for w in words if w)


def rank(note, words):
    return score(note["title"], words) * 4 + score(note["markdown"], words)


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

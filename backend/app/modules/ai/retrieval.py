"""Shared lexical retrieval. Scores are ranking hints, never confidence probabilities."""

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


def excerpt(text, words, limit=6000):
    """Select multiple relevant windows, retaining their order and showing omissions."""
    if len(text) <= limit:
        return text
    size = min(1400, limit)
    windows = [(i, text[i : i + size]) for i in range(0, len(text), max(1, size - 150))]
    ranked = sorted(windows, key=lambda w: (-score(w[1], words), w[0]))
    selected, used = [], 0
    for start, part in ranked:
        if selected and not score(part, words):
            continue
        if any(abs(start - old) < size - 150 for old, _ in selected):
            continue
        room = limit - used - (5 if selected else 0)
        if room <= 0:
            break
        part = part[:room]
        selected.append((start, part))
        used += len(part) + (5 if len(selected) > 1 else 0)
    return "\n[…]\n".join(part for _, part in sorted(selected))[:limit]

"""Bounded, traceable inputs for analysis; helpers never modify a note."""

from bisect import bisect_right
from collections import defaultdict
from functools import lru_cache
from heapq import nsmallest
from itertools import accumulate
import json
import re
from sqlalchemy import select
from app.core.errors import require, Problem
from app.core.types import canonical
from app.modules.catalog.schema import folders, sections
from app.modules.notes.document_parser import parser
from app.modules.notes.schema import notes
from .schema import classification_preferences as prefs

PART_SIZE = 12000
MAX_PARTS = 24


def directory_index(tx):
    query = select(folders.c.id, folders.c.name, folders.c.parent_id, folders.c.is_root).join(
        sections, sections.c.id == folders.c.section_id
    ).where(
        folders.c.library_id == tx.lid, folders.c.state == "active", sections.c.code != "inbox"
    )
    rows = {row.id: row for row in tx.conn.execute(query)}

    def names(fid):
        result, visited = [], set()
        while fid:
            if fid not in rows or fid in visited:
                return []
            visited.add(fid)
            _, name, fid, _ = rows[fid]
            result.append(name)
        result.reverse()
        return result

    examples = defaultdict(list)
    titles = select(notes.c.folder_id, notes.c.title).where(
        notes.c.library_id == tx.lid, notes.c.state == "active"
    ).order_by(notes.c.updated_at.desc())
    with tx.conn.execute(titles.execution_options(yield_per=128)) as recent:
        for fid, title in recent:
            if fid in rows and len(examples[fid]) < 3:
                examples[fid].append(title)

    preferences = tx.conn.execute(select(prefs.c.folder_id, prefs.c.keyword).where(
        prefs.c.library_id == tx.lid, prefs.c.enabled.is_(True)
    )).all()
    candidates = []
    for fid, folder in rows.items():
        path = names(fid)
        terms = re.findall(r"[a-z0-9+#]+|[\u4e00-\u9fff]{2,}",
                           " ".join(path + examples.get(fid, [])).casefold())
        candidates.append((folder, path, terms))
    return candidates, preferences


def directory_context(tx, note, index=None):
    candidates, preferences = index if index is not None else directory_index(tx)
    text = (note["title"] + " " + note["markdown"]).casefold()
    preferred = {fid for fid, keyword in preferences if keyword.casefold() in text}

    # Keep both term and substring scores bounded to this note.
    contains = lru_cache(maxsize=1024)(text.__contains__)

    @lru_cache(maxsize=1024)
    def weight(term):
        # Terms repeated along paths still contribute for every occurrence.
        return 8 * contains(term) + sum(contains(term[i:i + 2]) for i in range(len(term) - 1))

    def rank(item):
        (fid, _, _, root), path, terms = item
        score = sum(map(weight, terms))
        return (fid not in preferred, fid != note["folder_id"], not root, -score, path)

    return [
        dict(folder_id=f.id, name=f.name, parent_id=f.parent_id, path=path, preferred=f.id in preferred)
        for f, path, _ in nsmallest(100, candidates, key=rank) if path
    ]


def split_document(text, max_parts=MAX_PARTS):
    """Prefer parsed block boundaries, retaining every character including whitespace."""
    if len(text) < PART_SIZE // 2 and max_parts > 0:
        return [text], len(text)
    offsets = list(accumulate(map(len, text.splitlines(keepends=True)), initial=0))
    boundaries = sorted({offsets[t.map[1]] for t in parser.parse(text)
                         if t.map and t.type in {"inline", "fence", "code_block"}})
    parts, start = [], 0
    while start < len(text) and len(parts) < max_parts:
        limit = min(start + PART_SIZE, len(text))
        pos = bisect_right(boundaries, limit)
        end = boundaries[pos - 1] if pos and boundaries[pos - 1] >= start + PART_SIZE // 2 else limit
        parts.append(text[start:end])
        start = end
    return parts or [""], start


def _validate_analysis(result, evidence, allowed_folders):
    """The same strict contract is checked before aggregation and before publication."""
    from . import actions

    require(isinstance(result, dict), "PROVIDER_FORMAT", "分析必须是 JSON 对象", 422)
    require(
        isinstance(result.get("summary"), str)
        and bool(result["summary"].strip())
        and len(result["summary"]) <= 20000
        and all(
            isinstance(result.get(k), list)
            for k in ["keywords", "folder_candidates", "tag_suggestions"]
        )
        and all(
            len(result[k]) <= 30 and all(isinstance(v, str) and len(v) <= 128 for v in result[k])
            for k in ["keywords", "tag_suggestions"]
        )
        and len(result["folder_candidates"]) <= 20
        and all(
            isinstance(f, dict)
            and isinstance(f.get("folder_id"), str)
            and isinstance(f.get("reason", ""), str)
            for f in result["folder_candidates"]
        ),
        "PROVIDER_FORMAT",
        "分析格式不符合要求",
        422,
    )
    actions.validate_items(result, evidence)
    proposals = result.get("new_folder_proposals", [])
    require(
        isinstance(proposals, list)
        and len(proposals) <= 20
        and all(
            isinstance(p, dict)
            and isinstance(p.get("parent_id"), str)
            and isinstance(p.get("segments"), list)
            and 0 < len(p["segments"]) <= 20
            and all(isinstance(s, str) and 0 < len(s) <= 255 for s in p["segments"])
            for p in proposals
        ),
        "PROVIDER_FORMAT",
        "新建目录建议格式不符",
        422,
    )
    require(
        all(f["folder_id"] in allowed_folders for f in result["folder_candidates"])
        and all(p["parent_id"] in allowed_folders for p in proposals),
        "PROVIDER_FORMAT",
        "模型建议了未提供的目录",
        422,
    )


def finalize_analysis(result, evidence, folders):
    allowed = {f["folder_id"]: f for f in folders}
    _validate_analysis(result, evidence, allowed)
    result["folder_candidates"] = [
        f for f in result["folder_candidates"] if len(allowed[f["folder_id"]]["path"]) > 1
    ][:3]
    result["new_folder_proposals"] = [
        p for p in result.get("new_folder_proposals", []) if len(p["segments"]) <= 3
    ][:3]
    result["format_version"] = 2


class AnalysisParts:
    """One reviewed split, shared by the wire preview and the generation pass."""

    def __init__(self, prefix, data, max_parts=MAX_PARTS, split=split_document):
        self.prefix = prefix
        (source,) = data["evidence"]
        # Preserve sorted key order in the signed body without serializing the whole document.
        self.payload = json.loads(canonical({**data, "evidence": [{**source, "excerpt": ""}]}))
        self.payload["evidence"][0]["excerpt"] = source["excerpt"]
        self.parts, self.covered = split(source["excerpt"], max_parts)

    def part(self, index):
        evidence = [{**self.payload["evidence"][0], "excerpt": self.parts[index]}]
        data = {**self.payload, "part": index + 1, "parts": len(self.parts), "evidence": evidence}
        return [*self.prefix, {"role": "user", "content": json.dumps(data, ensure_ascii=False)}], evidence


def analyze_parts(plan, generate, progress, *, retry_format=True):
    payload, total = plan.payload, len(plan.parts)
    allowed = {f["folder_id"] for f in payload.get("folders", [])}
    outputs = []
    retries = 0

    def checked(current_messages, step, current_evidence):
        nonlocal retries
        for attempt in range(2):
            try:
                # Distinct dispatch identities preserve at-most-once calls per attempt.
                result = generate(current_messages, step * 2 + attempt)
                _validate_analysis(result, current_evidence, allowed)
                return result
            except Problem as exc:
                if exc.code != "PROVIDER_FORMAT" or attempt or not retry_format:
                    raise
                retries += 1
                correction = (
                    "\n上一次返回未通过校验：" + exc.message + "。请重新返回完整 JSON 对象。"
                    "必须包含 summary 非空字符串、keywords 字符串数组、folder_candidates 数组、"
                    "tag_suggestions 字符串数组；没有建议时数组为空，不能用 null。"
                    "目录 ID 只能使用提供的 folders，不能自行拼造。action_items 的 quote 必须逐字复制原文，"
                    "没有明确行动则用空数组。不要把多段汇总拼成原文引用；保留最后一段的结论和限制。"
                )
                current_messages = [
                    {**current_messages[0], "content": current_messages[0]["content"] + correction},
                    *current_messages[1:],
                ]
        raise AssertionError("unreachable")

    for index in range(total):
        progress(index, total)
        messages, evidence = plan.part(index)
        outputs.append(checked(messages, index, evidence))
    if total > 1:
        progress(total, total)
        result = checked(
            [
                plan.prefix[0],
                {
                    "role": "user",
                    "content": json.dumps(
                        {
                            "question": "汇总各段分析，保留否定、限制和冲突，不遗漏后段结论。返回同样的分析结构。",
                            "folders": payload.get("folders", []),
                            "part_results": outputs,
                        },
                        ensure_ascii=False,
                    ),
                },
            ],
            total,
            payload["evidence"],
        )
    else:
        result = outputs[0]
    length = len(payload["evidence"][0]["excerpt"])
    return {
        **result,
        "format_retries": retries,
        "coverage": {
            "read_characters": plan.covered,
            "total_characters": length,
            "parts": total,
            "complete": plan.covered == length,
        },
    }

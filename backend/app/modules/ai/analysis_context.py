"""Bounded, traceable inputs for analysis; helpers never modify a note."""

import json
import re
from sqlalchemy import select
from app.core.errors import require
from app.modules.catalog.schema import folders, sections
from app.modules.notes.document_parser import parse
from app.modules.notes.schema import notes

PART_SIZE = 12000
MAX_PARTS = 24


def directory_context(tx, note):
    rows = {
        f["id"]: dict(f)
        for f in tx.conn.execute(
            select(folders).join(sections, sections.c.id == folders.c.section_id).where(
                folders.c.library_id == tx.lid, folders.c.state == "active", sections.c.code != "inbox")
        ).mappings()
    }

    def names(fid):
        result, visited = [], set()
        while fid:
            if fid not in rows or fid in visited:
                return []
            visited.add(fid)
            result.append(rows[fid]["name"])
            fid = rows[fid]["parent_id"]
        return list(reversed(result))

    examples = {}
    for fid, title in tx.conn.execute(
        select(notes.c.folder_id, notes.c.title)
        .where(notes.c.library_id == tx.lid, notes.c.state == "active")
        .order_by(notes.c.updated_at.desc())
    ):
        if len(examples.setdefault(fid, [])) < 3:
            examples[fid].append(title)
    text = (note["title"] + " " + note["markdown"]).casefold()
    from .schema import classification_preferences
    preferred = {p["folder_id"] for p in tx.conn.execute(select(classification_preferences).where(
        classification_preferences.c.library_id == tx.lid, classification_preferences.c.enabled.is_(True)
    )).mappings() if p["keyword"].casefold() in text}

    def rank(f):
        terms = re.findall(
            r"[a-z0-9+#]+|[\u4e00-\u9fff]{2,}",
            " ".join(names(f["id"]) + examples.get(f["id"], [])).casefold(),
        )
        score = sum(8 for t in terms if t in text)
        score += sum(1 for t in terms for i in range(len(t) - 1) if t[i : i + 2] in text)
        return (f["id"] in preferred, f["id"] == note["folder_id"], f["is_root"], score)

    chosen = sorted(rows.values(), key=lambda f: (*[-int(v) for v in rank(f)], names(f["id"])))[
        :100
    ]
    return [
        {
            "folder_id": f["id"],
            "name": f["name"],
            "parent_id": f["parent_id"],
            "path": names(f["id"]),
            "preferred": f["id"] in preferred,
        }
        for f in chosen
        if names(f["id"])
    ]


def split_document(text, max_parts=MAX_PARTS):
    """Prefer parsed block boundaries, retaining every character including whitespace."""
    boundaries = sorted({b["source_end"] for b in parse(text)[2]})
    parts, start = [], 0
    while start < len(text) and len(parts) < max_parts:
        limit = min(start + PART_SIZE, len(text))
        ends = [end for end in boundaries if start + PART_SIZE // 2 <= end <= limit]
        end = max(ends) if ends else limit
        parts.append(text[start:end])
        start = end
    return parts or [""], start


def analyze_parts(messages, generate, progress, max_parts=MAX_PARTS):
    payload = json.loads(messages[-1]["content"])
    evidence = payload["evidence"][0]
    parts, covered = split_document(evidence["excerpt"], max_parts)
    outputs = []
    for index, part in enumerate(parts):
        progress(index, len(parts))
        data = {
            **payload,
            "part": index + 1,
            "parts": len(parts),
            "evidence": [{**evidence, "excerpt": part}],
        }
        result = generate(
            [*messages[:-1], {"role": "user", "content": json.dumps(data, ensure_ascii=False)}],
            index,
        )
        require(
            isinstance(result, dict) and isinstance(result.get("summary"), str) and bool(result["summary"].strip()),
            "PROVIDER_FORMAT",
            "模型未返回有效摘要",
            422,
        )
        outputs.append(result)
    if len(outputs) > 1:
        progress(len(parts), len(parts))
        result = generate(
            [
                messages[0],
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
            len(parts),
        )
    else:
        result = outputs[0]
    require(isinstance(result, dict), "PROVIDER_FORMAT", "分析格式不符合要求", 422)
    return {
        **result,
        "coverage": {
            "read_characters": covered,
            "total_characters": len(evidence["excerpt"]),
            "parts": len(parts),
            "complete": covered == len(evidence["excerpt"]),
        },
    }

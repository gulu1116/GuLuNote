"""Bounded text-only PDF extraction in a disposable subprocess, without OCR."""

import hashlib
import json
import resource
import sys
from pathlib import Path


def extract(path):
    from pypdf import PdfReader

    raw = Path(path).read_bytes()
    if len(raw) > 20 * 1024 * 1024 or not raw.startswith(b"%PDF-"):
        return {"error": "PDF_INVALID"}
    reader = PdfReader(path, strict=False)
    if reader.is_encrypted:
        return {"error": "PDF_ENCRYPTED"}
    total = len(reader.pages)
    pages, empty, used, processed, truncated = [], [], 0, 0, False
    for index in range(min(total, 100)):
        text = reader.pages[index].extract_text() or ""
        processed += 1
        room = 120000 - used
        if len(text) > room:
            truncated = True
        text = text[:room]
        used += len(text)
        if text.strip():
            pages.append({"page": index + 1, "text": text})
        else:
            empty.append(index + 1)
        if used >= 120000:
            break
    if not pages:
        return {"error": "PDF_NO_TEXT"}
    return {
        "sha256": hashlib.sha256(raw).hexdigest(),
        "pages": pages,
        "coverage": {
            "total_pages": total,
            "processed_pages": processed,
            "text_pages": len(pages),
            "empty_pages": empty,
            "characters": used,
            "partial": processed < total or bool(empty) or truncated,
            "truncated": truncated,
        },
    }


if __name__ == "__main__":
    resource.setrlimit(resource.RLIMIT_AS, (512 * 1024 * 1024,) * 2)
    resource.setrlimit(resource.RLIMIT_CPU, (20, 20))
    resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
    try:
        result = extract(sys.argv[1])
    except MemoryError:
        result = {"error": "PDF_LIMIT"}
    except Exception:
        result = {"error": "PDF_INVALID"}
    print(json.dumps(result, ensure_ascii=False))

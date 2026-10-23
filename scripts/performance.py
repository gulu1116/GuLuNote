"""Real API/MySQL timing on synthetic data; never run on a user database."""

import json
import os
import platform
import statistics
import time
from pathlib import Path
from uuid import uuid4
from sqlalchemy import text
from sqlalchemy.engine import make_url
from fastapi.testclient import TestClient
from app.core.config import Config
from app.infrastructure.db import Database
from app.main import create_app

cfg = Config.load()
assert cfg.mode == "test" and make_url(cfg.db_url).database.startswith("gulunote_test")
assert "test" in cfg.root.parts
cfg.prepare()
db = Database(cfg)
with db.engine.connect() as c:
    assert c.scalar(text("SELECT COUNT(*) FROM notes")) == 0, "Use a fresh dedicated test database"
    mysql = c.scalar(text("SELECT VERSION()"))
results = {}
with TestClient(create_app(cfg, management=True)) as c:
    b = c.get("/api/v1/bootstrap").json()["data"]
    c.headers["X-CSRF-Token"] = b["csrf_token"]
    ids = []
    body = ("这是合成性能资料，用于验证千篇规模的真实数据库查询，不含用户资料。\n" * 200)[:5000]
    for i in range(1000):
        r = c.post(
            "/api/v1/notes",
            json={
                "operation_id": str(uuid4()),
                "library_epoch": b["library_epoch"],
                "title": f"性能资料{i:04}",
                "markdown": body,
            },
        )
        assert r.status_code == 200, r.text
        ids.append(r.json()["data"]["id"])
    cases = {
        "open_note_api": "/api/v1/notes/" + ids[0],
        "search_one": "/api/v1/search?q=性能资料0500",
        "search_all_first_page": "/api/v1/search?q=合成",
        "notes_first_page": "/api/v1/notes?limit=100",
        "bundle_50": "/api/v1/sync/note-bundles?note_ids=" + ",".join(ids[:50]),
    }
    for name, path in cases.items():
        samples = []
        failures = 0
        for _ in range(30):
            started = time.perf_counter()
            r = c.get(path)
            samples.append((time.perf_counter() - started) * 1000)
            failures += r.status_code != 200
        samples.sort()
        results[name] = {
            "samples": 30,
            "p50_ms": round(statistics.median(samples), 2),
            "p95_ms": round(samples[28], 2),
            "max_ms": round(max(samples), 2),
            "failures": failures,
        }
info = {
    "measurement": "in-process real FastAPI/MySQL warm repeated calls; excludes browser/network",
    "notes": 1000,
    "characters_per_note": len(body),
    "python": platform.python_version(),
    "mysql": mysql,
    "os": platform.platform(),
    "cpu_count": os.cpu_count(),
    "results": results,
}
evidence = Path(os.getenv("GULUNOTE_EVIDENCE_DIR", str(cfg.root / "evidence")))
evidence.mkdir(parents=True, exist_ok=True)
(evidence / "performance.json").write_text(json.dumps(info, ensure_ascii=False, indent=2))
print(json.dumps(info, ensure_ascii=False, indent=2))

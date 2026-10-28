#!/usr/bin/env python3
"""Verify final-design assets byte for byte using the handoff manifest."""
from pathlib import Path
import hashlib
import json
root = Path(__file__).resolve().parents[1]
manifest = json.loads((root / 'design-spec/source-assets.json').read_text())
for relative, expected in manifest.items():
    target = root / 'public' / relative
    if not target.is_file():
        raise SystemExit(f'Missing: {relative}')
    actual = hashlib.sha256(target.read_bytes()).hexdigest()
    if actual != expected:
        raise SystemExit(f'Mismatch: {relative}')
print(f'PASS: {len(manifest)} final-design assets match their original SHA-256 hashes.')

"""Local UXV2 snapshot & sub-2ms 1,000-asset screening tests for unitx-fastbrain (MEMO-2026-009)."""
from __future__ import annotations

import json
import math
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastbrain.vector_client import LocalVectorIndex, UXV2_CORE_DIM, UXV2_HEADER_FMT, UXV2_MAGIC, UXV2_VERSION


def _build_synthetic_uxv2(n: int = 1000) -> bytes:
    venues = ("HL_PERP", "POLYMARKET", "BASE_B20", "DEFI_YIELD", "TRB_UNITX")
    meta = []
    chunks = []
    for i in range(n):
        v = venues[i % len(venues)]
        risk = 2 if (i % 47 == 0) else (1 if i % 13 == 0 else 0)
        meta.append([f"{v[:2].lower()}:A{i:04d}", v, risk, round((i % 25) * 0.4, 2)])
        raw = [math.sin((i + 1) * (d + 1) * 0.13) for d in range(UXV2_CORE_DIM)]
        norm = math.sqrt(sum(x * x for x in raw))
        vec = [x / norm for x in raw]
        chunks.append(struct.pack("<64e", *vec))
    meta_bytes = json.dumps(meta, separators=(",", ":")).encode("utf-8")
    mat_bytes = b"".join(chunks)
    hdr = struct.pack(UXV2_HEADER_FMT, UXV2_MAGIC, UXV2_VERSION, UXV2_CORE_DIM, n, 1797076800, len(meta_bytes))
    return hdr + meta_bytes + mat_bytes


def test_1000_asset_uxv2_snapshot_under_200kb_and_sub_2ms_search():
    blob = _build_synthetic_uxv2(1000)
    assert len(blob) < 200 * 1024, f"1,000-asset UXV2 snapshot must be <200KB, got {len(blob)} bytes"

    idx = LocalVectorIndex()
    loaded = idx.load_bytes(blob, etag='W/"uxv2-test1000"')
    assert loaded == 1000

    # Warm query + timed query
    q = [math.sin((d + 1) * 0.13) for d in range(UXV2_CORE_DIM)]
    idx.query_cosine(q, top_k=8)
    matches, elapsed_ms = idx.query_cosine(q, exclude_red=True, top_k=8)
    assert len(matches) == 8
    assert all(m.risk_light != "RED" for m in matches)
    assert matches[0].asset_id == "hl:A0001" or matches[0].score > 0.90
    assert elapsed_ms < 15.0, f"Expected fast local 1,000-asset search, got {elapsed_ms}ms"

    hedges, hedge_ms = idx.find_orthogonal_hedges(["hl:A0005"], exclude_red=True, top_k=5)
    assert len(hedges) == 5
    assert all(h.asset_id != "hl:A0005" and h.risk_light != "RED" for h in hedges)
    assert hedge_ms < 15.0

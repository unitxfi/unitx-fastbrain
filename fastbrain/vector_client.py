"""Local Zero-Token, Sub-2ms Cross-Venue Vector Snapshot Client (`UXV2`).

Downloads the stateless `<200 KB` FP16 cross-venue matrix from
`GET /api/v2/vectors/snapshot.bin` (with `ETag` / `304 Not Modified` caching)
and performs 100% local cosine screening & left-tail orthogonal hedge matching
in memory — 0 LLM tokens, 0 strategy leakage to any cloud server.
"""
from __future__ import annotations

import json
import math
import struct
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

try:
    import numpy as _np  # type: ignore
except ImportError:  # pragma: no cover
    _np = None

UXV2_MAGIC = b"UXV2"
UXV2_VERSION = 2
UXV2_CORE_DIM = 64
UXV2_HEADER_FMT = "<4sHHIQI"
RISK_CODE_LABELS = {0: "GREEN", 1: "YELLOW", 2: "RED"}


@dataclass
class LocalVectorMatch:
    asset_id: str
    venue: str
    risk_light: str
    primary_metric: float
    score: float


class LocalVectorIndex:
    """In-memory decoded `UXV2` snapshot supporting `<2ms` 1,000-asset cosine search."""

    def __init__(self) -> None:
        self.etag: str = ""
        self.ts: int = 0
        self.dim: int = UXV2_CORE_DIM
        self.count: int = 0
        self.meta: list[list[Any]] = []
        self._id_to_idx: dict[str, int] = {}
        self._vectors_py: list[tuple[float, ...]] = []
        self._matrix_np: Any = None
        self._tail_np: Any = None

    def load_bytes(self, blob: bytes, etag: str = "") -> int:
        if len(blob) < 24:
            raise ValueError("Invalid UXV2 snapshot: header truncated")
        magic, ver, dim, count, ts, meta_len = struct.unpack(UXV2_HEADER_FMT, blob[:24])
        if magic != UXV2_MAGIC or ver != UXV2_VERSION or dim != UXV2_CORE_DIM:
            raise ValueError(f"Unsupported UXV2 header: magic={magic!r} ver={ver} dim={dim}")
        meta_end = 24 + meta_len
        meta_rows = json.loads(blob[24:meta_end].decode("utf-8"))
        mat_bytes = blob[meta_end : meta_end + count * dim * 2]
        if len(mat_bytes) != count * dim * 2:
            raise ValueError("Invalid UXV2 snapshot: matrix truncated")

        self.meta = meta_rows
        self.count = count
        self.dim = dim
        self.ts = ts
        if etag:
            self.etag = etag
        self._id_to_idx = {str(r[0]): idx for idx, r in enumerate(meta_rows)}

        if _np is not None:
            mat = _np.frombuffer(mat_bytes, dtype="<f2").reshape((count, dim)).astype(_np.float32)
            norms = _np.linalg.norm(mat, axis=1, keepdims=True)
            norms[norms < 1e-12] = 1.0
            self._matrix_np = mat / norms
            tail = mat[:, 48:64]
            tnorms = _np.linalg.norm(tail, axis=1, keepdims=True)
            tnorms[tnorms < 1e-12] = 1.0
            self._tail_np = tail / tnorms
            self._vectors_py = []
        else:
            stride = dim * 2
            rows: list[tuple[float, ...]] = []
            for idx in range(count):
                off = idx * stride
                raw = struct.unpack(f"<{dim}e", mat_bytes[off : off + stride])
                nrm = math.sqrt(sum(x * x for x in raw))
                rows.append(tuple(x / nrm for x in raw) if nrm > 1e-12 else raw)
            self._vectors_py = rows
            self._matrix_np = None
            self._tail_np = None
        return count

    def sync_http(self, base_url: str = "https://unitxfi.com", timeout_secs: float = 5.0) -> dict[str, Any]:
        """Fetch latest `<200 KB` `UXV2` snapshot using `If-None-Match` ETag revalidation."""
        t0 = time.perf_counter()
        url = f"{base_url.rstrip('/')}/api/v2/vectors/snapshot.bin"
        headers = {"User-Agent": "unitx-fastbrain/2.6"}
        if self.etag:
            headers["If-None-Match"] = self.etag
        req = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout_secs) as resp:
                blob = resp.read()
                new_etag = resp.headers.get("ETag", "")
                n = self.load_bytes(blob, etag=new_etag)
                return {
                    "ok": True,
                    "status": 200,
                    "bytes": len(blob),
                    "count": n,
                    "etag": self.etag,
                    "sync_ms": round((time.perf_counter() - t0) * 1000.0, 3),
                }
        except urllib.error.HTTPError as e:
            if e.code == 304:
                return {
                    "ok": True,
                    "status": 304,
                    "bytes": 0,
                    "count": self.count,
                    "etag": self.etag,
                    "sync_ms": round((time.perf_counter() - t0) * 1000.0, 3),
                }
            raise

    def query_cosine(
        self,
        query_vec: list[float],
        venues: set[str] | None = None,
        exclude_red: bool = True,
        top_k: int = 8,
    ) -> tuple[list[LocalVectorMatch], float]:
        """Local 0-Token cosine screening across all loaded assets (returns matches + elapsed_ms)."""
        t0 = time.perf_counter()
        if self.count == 0:
            return [], 0.0
        if len(query_vec) != self.dim:
            raise ValueError(f"query_vec must have length {self.dim}")

        if _np is not None and self._matrix_np is not None:
            q = _np.asarray(query_vec, dtype=_np.float32)
            qn = float(_np.linalg.norm(q))
            if qn > 1e-12:
                q = q / qn
            scores = self._matrix_np @ q
            candidates: list[tuple[float, int]] = []
            for idx, sc in enumerate(scores.tolist()):
                row = self.meta[idx]
                if venues and row[1] not in venues:
                    continue
                if exclude_red and row[2] == 2:
                    continue
                candidates.append((sc, idx))
        else:
            qn = math.sqrt(sum(x * x for x in query_vec))
            q_norm = [x / qn for x in query_vec] if qn > 1e-12 else query_vec
            candidates = []
            for idx, vec in enumerate(self._vectors_py):
                row = self.meta[idx]
                if venues and row[1] not in venues:
                    continue
                if exclude_red and row[2] == 2:
                    continue
                sc = sum(a * b for a, b in zip(q_norm, vec))
                candidates.append((sc, idx))

        candidates.sort(key=lambda x: x[0], reverse=True)
        out = [
            LocalVectorMatch(
                asset_id=str(self.meta[idx][0]),
                venue=str(self.meta[idx][1]),
                risk_light=RISK_CODE_LABELS.get(int(self.meta[idx][2]), "GREEN"),
                primary_metric=float(self.meta[idx][3]),
                score=round((sc + 1.0) / 2.0, 4),
            )
            for sc, idx in candidates[: max(1, top_k)]
        ]
        return out, round((time.perf_counter() - t0) * 1000.0, 3)

    def find_orthogonal_hedges(
        self,
        held_asset_ids: list[str],
        venues: set[str] | None = None,
        exclude_red: bool = True,
        top_k: int = 5,
    ) -> tuple[list[LocalVectorMatch], float]:
        """Local `<2ms` left-tail orthogonal hedge search on core dims `[48..64]`."""
        t0 = time.perf_counter()
        if self.count == 0:
            return [], 0.0
        held_set = set(held_asset_ids)
        indices = [self._id_to_idx[h] for h in held_set if h in self._id_to_idx]
        if not indices:
            return [], round((time.perf_counter() - t0) * 1000.0, 3)

        if _np is not None and self._tail_np is not None:
            comp = self._tail_np[indices].mean(axis=0)
            cn = float(_np.linalg.norm(comp))
            if cn > 1e-12:
                comp = comp / cn
            corrs = self._tail_np @ comp
            ranked: list[tuple[float, int]] = []
            for idx, corr in enumerate(corrs.tolist()):
                row = self.meta[idx]
                if row[0] in held_set:
                    continue
                if venues and row[1] not in venues:
                    continue
                if exclude_red and row[2] == 2:
                    continue
                ranked.append(((1.0 - corr) / 2.0, idx))
        else:
            comp = [0.0] * 16
            for i in indices:
                t = self._vectors_py[i][48:64]
                for j in range(16):
                    comp[j] += t[j]
            cn = math.sqrt(sum(x * x for x in comp))
            if cn > 1e-12:
                comp = [x / cn for x in comp]
            ranked = []
            for idx, vec in enumerate(self._vectors_py):
                row = self.meta[idx]
                if row[0] in held_set:
                    continue
                if venues and row[1] not in venues:
                    continue
                if exclude_red and row[2] == 2:
                    continue
                t = vec[48:64]
                tn = math.sqrt(sum(x * x for x in t))
                corr = sum(a * (b / tn) for a, b in zip(comp, t)) if tn > 1e-12 else 0.0
                ranked.append(((1.0 - corr) / 2.0, idx))

        ranked.sort(key=lambda x: x[0], reverse=True)
        out = [
            LocalVectorMatch(
                asset_id=str(self.meta[idx][0]),
                venue=str(self.meta[idx][1]),
                risk_light=RISK_CODE_LABELS.get(int(self.meta[idx][2]), "GREEN"),
                primary_metric=float(self.meta[idx][3]),
                score=round(ortho, 4),
            )
            for ortho, idx in ranked[: max(1, top_k)]
        ]
        return out, round((time.perf_counter() - t0) * 1000.0, 3)

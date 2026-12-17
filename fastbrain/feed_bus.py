"""Zero-Copy Shared Host Feed Bus Client for UnitX Split-Zone Trusted Shells (`MEMO-2026-015`).

Reads live Hyperliquid mids, asset metadata, Sensum risk lights, and AV256 status from
the host-level `host_feed_relay.py` (`/run/unitx-feed/snapshot.json` or `/run/unitx-feed/bus.sock`)
in <0.5ms with ZERO upstream Hyperliquid HTTP/WS connections per container.
Falls back cleanly to `None` when running locally outside UnitX Edge.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import time
from typing import Any

from unitx_sdk.types import SensumSignal

MAX_FEED_AGE_MS = 15_000


class HostFeedBusClient:
    """Reads read-only shared snapshots from `/run/unitx-feed` with strict freshness check."""

    def __init__(self, feed_dir: str = "", max_age_ms: int = MAX_FEED_AGE_MS) -> None:
        self.feed_dir = Path(feed_dir.strip()) if feed_dir.strip() else None
        self.max_age_ms = max(1_000, int(max_age_ms))
        self.last_source: str = "direct_http"

    @property
    def enabled(self) -> bool:
        return self.feed_dir is not None

    async def _query_unix_socket(self, sock_path: Path) -> dict[str, Any] | None:
        if not sock_path.exists():
            return None
        writer: asyncio.StreamWriter | None = None
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_unix_connection(str(sock_path), limit=2 * 1024 * 1024),
                timeout=0.08,
            )
            writer.write(b'{"op":"snapshot"}\n')
            await writer.drain()
            raw = await asyncio.wait_for(reader.readline(), timeout=0.12)
            if not raw:
                return None
            data = json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) else None
        except Exception:
            return None
        finally:
            if writer is not None:
                try:
                    writer.close()
                    await writer.wait_closed()
                except Exception:
                    pass

    def _read_snapshot_file(self, snap_path: Path) -> dict[str, Any] | None:
        if not snap_path.is_file():
            return None
        try:
            data = json.loads(snap_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    async def read_snapshot(self) -> dict[str, Any] | None:
        """Return fresh shared-bus snapshot dict or None if unavailable/stale."""
        if self.feed_dir is None:
            self.last_source = "direct_http"
            return None

        # Prefer atomic tmpfs snapshot file (<0.2ms, works over :ro bind-mounts with zero socket overhead),
        # fall back to Unix socket query if snapshot file hasn't flushed yet.
        snap = self._read_snapshot_file(self.feed_dir / "snapshot.json")
        src = "shared_bus_file"
        if snap is None:
            snap = await self._query_unix_socket(self.feed_dir / "bus.sock")
            src = "shared_bus_sock"
        if not snap:
            self.last_source = "direct_http"
            return None

        mids = snap.get("mids")
        if not isinstance(mids, dict) or not mids:
            self.last_source = "direct_http"
            return None

        bus = snap.get("bus") or {}
        last_mids_ts = int(bus.get("last_mids_ts_ms") or snap.get("ts_ms") or 0)
        age_ms = int(time.time() * 1000) - last_mids_ts
        if last_mids_ts <= 0 or age_ms > self.max_age_ms:
            self.last_source = "direct_http_stale_bus"
            return None

        self.last_source = src
        return snap

    @staticmethod
    def parse_sensum_map(snap: dict[str, Any]) -> dict[str, SensumSignal]:
        raw = snap.get("sensum_map") or {}
        out: dict[str, SensumSignal] = {}
        if not isinstance(raw, dict):
            return out
        for sym, row in raw.items():
            if not isinstance(row, dict):
                continue
            s = str(row.get("symbol") or sym).upper()
            out[s] = SensumSignal(
                symbol=s,
                risk_light=str(row.get("risk_light") or "GREEN").upper(),
                conflict_entropy=float(row.get("conflict_entropy") or 0.2),
                headline=str(row.get("headline") or ""),
                evidence_handle=str(row.get("evidence_handle") or ""),
            )
        return out

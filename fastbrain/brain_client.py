"""UnitX Quant-Brain API, Heartbeat, and Provenance Client (4s timeout -> deterministic survival fallback)."""
from __future__ import annotations

from typing import Any

import httpx

from .config import FastBrainConfig


class QuantBrainClient:
    def __init__(self, cfg: FastBrainConfig, timeout_secs: float = 4.5) -> None:
        self.cfg = cfg
        self._timeout = timeout_secs
        headers = {"Content-Type": "application/json"}
        if cfg.unitx_api_key:
            if cfg.unitx_api_key.count(".") == 2:
                headers["Authorization"] = f"Bearer {cfg.unitx_api_key}"
            else:
                headers["X-API-Key"] = cfg.unitx_api_key
        self._http = httpx.AsyncClient(base_url=cfg.unitx_base_url, headers=headers, timeout=timeout_secs)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def decide(self, state_payload: dict[str, Any]) -> dict[str, Any]:
        """Request low-cost Quant-Brain decision. Never raises on outage; degrades safely."""
        if not self.cfg.unitx_api_key:
            return self._survival_fallback("NO_API_KEY")
        try:
            resp = await self._http.post("/api/v2/brain/decide", json=state_payload)
            if resp.status_code != 200:
                return self._survival_fallback(f"HTTP_{resp.status_code}")
            data = resp.json()
            if not isinstance(data, dict) or not data.get("ok"):
                return self._survival_fallback("INVALID_PAYLOAD")
            return data
        except Exception as exc:
            return self._survival_fallback(type(exc).__name__)

    async def fetch_defi_overview(self) -> list[dict[str, Any]]:
        try:
            resp = await self._http.get("/api/v2/defi/overview")
            if resp.status_code == 200:
                body = resp.json()
                return list(body.get("pools") or [])
        except Exception:
            pass
        return []

    async def send_heartbeat(self, payload: dict[str, Any]) -> bool:
        """Send strictly sanitized telemetry (zero strategy code, zero private keys)."""
        if not self.cfg.unitx_api_key or not self.cfg.telemetry_opt_in:
            return False
        try:
            resp = await self._http.post("/api/v2/edge/heartbeat", json=payload)
            return resp.status_code == 200
        except Exception:
            return False

    async def record_provenance(self, receipt: dict[str, Any]) -> bool:
        """Append cryptographic provenance receipt (code_sha256 + snapshot hash + verdict + settlement ref)."""
        if not self.cfg.unitx_api_key:
            return False
        try:
            resp = await self._http.post("/api/v2/provenance/receipts", json=receipt)
            return resp.status_code in (200, 201)
        except Exception:
            return False

    @staticmethod
    def _survival_fallback(reason: str) -> dict[str, Any]:
        return {
            "ok": True,
            "tier": "DETERMINISTIC_SURVIVAL",
            "action": "HOLD",
            "target_max_leverage": 2.0,
            "ratchet_trigger_bps": 80,
            "pause_new_entries_mins": 0,
            "confidence": 1.0,
            "headline_zh": f"大脑离线降级({reason})，原生止损与保本棘轮照常守护",
            "headline_en": f"Brain fallback ({reason}); native L1 stops & breakeven ratchet remain active",
            "tokens_used": 0,
            "est_cost_usd": 0.0,
            "est_saved_vs_raw_llm_usd": 0.0,
        }

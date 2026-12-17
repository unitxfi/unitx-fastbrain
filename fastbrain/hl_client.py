"""Hyperliquid Official Non-Custodial L1 Client (Agent API Key, cloid, updateLeverage, RTT probe)."""
from __future__ import annotations

import hashlib
import struct
import time
from typing import Any

import httpx
from eth_account import Account

from .config import FastBrainConfig

HL_INFO_URL = "https://api.hyperliquid.xyz/info"
HL_EXCHANGE_URL = "https://api.hyperliquid.xyz/exchange"


def _msgpack_pack(obj: Any) -> bytes:
    """Zero-dependency pure-Python MsgPack encoder for Hyperliquid L1 action hashing."""
    if obj is None:
        return b"\xc0"
    if isinstance(obj, bool):
        return b"\xc3" if obj else b"\xc2"
    if isinstance(obj, int):
        if 0 <= obj <= 0x7F:
            return bytes([obj])
        if -32 <= obj < 0:
            return struct.pack("b", obj)
        if -128 <= obj < -32:
            return b"\xd0" + struct.pack("b", obj)
        if -32768 <= obj < -128:
            return b"\xd1" + struct.pack(">h", obj)
        if -0x80000000 <= obj < -32768:
            return b"\xd2" + struct.pack(">i", obj)
        if obj < -0x80000000:
            return b"\xd3" + struct.pack(">q", obj)
        if 0 <= obj <= 0xFF:
            return b"\xcc" + struct.pack("B", obj)
        if 0 <= obj <= 0xFFFF:
            return b"\xcd" + struct.pack(">H", obj)
        if 0 <= obj <= 0xFFFFFFFF:
            return b"\xce" + struct.pack(">I", obj)
        return b"\xcf" + struct.pack(">Q", obj)
    if isinstance(obj, str):
        b = obj.encode("utf-8")
        n = len(b)
        if n <= 31:
            return bytes([0xA0 | n]) + b
        if n <= 0xFF:
            return b"\xd9" + struct.pack("B", n) + b
        return b"\xda" + struct.pack(">H", n) + b
    if isinstance(obj, (list, tuple)):
        n = len(obj)
        head = bytes([0x90 | n]) if n <= 15 else (b"\xdc" + struct.pack(">H", n))
        return head + b"".join(_msgpack_pack(x) for x in obj)
    if isinstance(obj, dict):
        n = len(obj)
        head = bytes([0x80 | n]) if n <= 15 else (b"\xde" + struct.pack(">H", n))
        return head + b"".join(_msgpack_pack(k) + _msgpack_pack(v) for k, v in obj.items())
    raise TypeError(f"Unsupported msgpack type: {type(obj).__name__}")


def _keccak_bytes(data: bytes) -> bytes:
    from eth_utils import keccak

    return bytes(keccak(data))


def _sign_l1_action(agent_key: str, action: dict[str, Any], nonce: int, is_mainnet: bool = True) -> dict[str, Any]:
    packed = _msgpack_pack(action) + nonce.to_bytes(8, "big") + b"\x00"
    conn_id = _keccak_bytes(packed)
    typed = {
        "domain": {
            "chainId": 1337,
            "name": "Exchange",
            "verifyingContract": "0x0000000000000000000000000000000000000000",
            "version": "1",
        },
        "types": {
            "Agent": [
                {"name": "source", "type": "string"},
                {"name": "connectionId", "type": "bytes32"},
            ],
            "EIP712Domain": [
                {"name": "name", "type": "string"},
                {"name": "version", "type": "string"},
                {"name": "chainId", "type": "uint256"},
                {"name": "verifyingContract", "type": "address"},
            ],
        },
        "primaryType": "Agent",
        "message": {
            "source": "a" if is_mainnet else "b",
            "connectionId": conn_id,
        },
    }
    signed = Account.sign_typed_data(agent_key, full_message=typed)
    sig_hex = signed.signature.hex()
    if sig_hex.startswith("0x"):
        sig_hex = sig_hex[2:]
    return {
        "r": "0x" + sig_hex[:64],
        "s": "0x" + sig_hex[64:128],
        "v": int(sig_hex[128:130], 16),
    }


def _fmt_px(px: float) -> str:
    """Hyperliquid L1 strict 5-significant-figures price formatting (max 6 decimals, no trailing zeros)."""
    if px <= 0:
        return "0"
    if px >= 100_000:
        return f"{px:.0f}"
    s = f"{px:.5g}"
    if "e" in s or "E" in s:
        s = f"{px:.6f}"
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s


def _fmt_sz(size: float, sz_dec: int) -> str:
    s = f"{abs(size):.{sz_dec}f}"
    return s.rstrip("0").rstrip(".") if "." in s else s


def hl_order_receipt_ok(res: dict[str, Any]) -> bool:
    if not isinstance(res, dict) or res.get("status") != "ok":
        return False
    if res.get("dry_run"):
        return True
    statuses = (((res.get("response") or {}).get("data") or {}).get("statuses") or [])
    if statuses and isinstance(statuses[0], dict) and statuses[0].get("error"):
        return False
    return True


class HyperliquidClient:
    def __init__(self, cfg: FastBrainConfig) -> None:
        self.cfg = cfg
        self._http = httpx.AsyncClient(timeout=8.0, headers={"Content-Type": "application/json"})
        self._asset_index: dict[str, tuple[int, int]] = {}
        self._synced_leverage: dict[str, int] = {}
        self._last_nonce: int = 0
        self.builder_approved: bool | None = None

    async def aclose(self) -> None:
        await self._http.aclose()

    async def measure_rtt_ms(self) -> float:
        t0 = time.perf_counter()
        resp = await self._http.post(HL_INFO_URL, json={"type": "meta"})
        resp.raise_for_status()
        rtt = (time.perf_counter() - t0) * 1000.0
        data = resp.json()
        for idx, item in enumerate(data.get("universe") or []):
            name = str(item.get("name", "")).upper()
            if name:
                self._asset_index[name] = (idx, int(item.get("szDecimals", 4)))
        return round(rtt, 2)

    async def fetch_mids(self) -> dict[str, float]:
        resp = await self._http.post(HL_INFO_URL, json={"type": "allMids"})
        resp.raise_for_status()
        raw = resp.json() or {}
        return {k.upper(): float(v) for k, v in raw.items() if float(v) > 0}

    async def fetch_account_state(self, wallet: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        r1 = await self._http.post(HL_INFO_URL, json={"type": "clearinghouseState", "user": wallet})
        r1.raise_for_status()
        r2 = await self._http.post(HL_INFO_URL, json={"type": "frontendOpenOrders", "user": wallet})
        r2.raise_for_status()
        return r1.json() or {}, r2.json() or []

    async def _ensure_asset_meta(self) -> None:
        if not self._asset_index:
            await self.measure_rtt_ms()

    def _next_nonce(self) -> int:
        now_ms = int(time.time() * 1000)
        self._last_nonce = max(now_ms, self._last_nonce + 1)
        return self._last_nonce

    def _require_asset(self, coin: str) -> tuple[int, int]:
        sym = coin.upper().strip()
        if sym not in self._asset_index:
            raise ValueError(f"Unknown Hyperliquid asset '{sym}' (fail-closed: refusing BTC asset_id=0 fallback)")
        return self._asset_index[sym]

    async def _post_exchange(self, action: dict[str, Any]) -> dict[str, Any]:
        if self.cfg.dry_run or not self.cfg.agent_private_key:
            return {"status": "ok", "dry_run": True, "action_type": action.get("type")}
        nonce = self._next_nonce()
        sig = _sign_l1_action(self.cfg.agent_private_key, action, nonce, is_mainnet=True)
        resp = await self._http.post(
            HL_EXCHANGE_URL,
            json={"action": action, "nonce": nonce, "signature": sig, "vaultAddress": None},
        )
        return resp.json()

    async def sync_leverage(self, coin: str, leverage: float) -> dict[str, Any]:
        await self._ensure_asset_meta()
        sym = coin.upper()
        lev_int = max(1, min(3, int(round(leverage))))
        if self._synced_leverage.get(sym) == lev_int:
            return {"status": "ok", "cached": True, "leverage": lev_int}
        asset_id, _ = self._require_asset(sym)
        res = await self._post_exchange(
            {"type": "updateLeverage", "asset": asset_id, "isCross": True, "leverage": lev_int}
        )
        if res.get("status") == "ok":
            self._synced_leverage[sym] = lev_int
        return res

    async def submit_ioc_order(
        self,
        coin: str,
        is_buy: bool,
        size: float,
        limit_px: float,
        reduce_only: bool,
        cloid: str,
    ) -> dict[str, Any]:
        await self._ensure_asset_meta()
        sym = coin.upper()
        asset_id, sz_dec = self._require_asset(sym)
        order = {
            "a": asset_id,
            "b": is_buy,
            "p": _fmt_px(limit_px),
            "s": _fmt_sz(size, sz_dec),
            "r": reduce_only,
            "t": {"limit": {"tif": "Ioc"}},
            "c": cloid,
        }
        action: dict[str, Any] = {"type": "order", "orders": [order], "grouping": "na"}
        if self.cfg.builder_address and self.cfg.builder_fee_bps > 0 and self.builder_approved is not False:
            action["builder"] = {"b": self.cfg.builder_address, "f": self.cfg.builder_fee_bps * 10}
        res = await self._post_exchange(action)
        # Never silently drop an order if builder fee isn't approved yet; retry cleanly without builder tag
        if res.get("status") == "err" and "builder" in str(res.get("response", "")).lower() and "builder" in action:
            self.builder_approved = False
            action.pop("builder", None)
            res = await self._post_exchange(action)
        return res

    async def place_native_stop_order(
        self,
        coin: str,
        close_is_buy: bool,
        size: float,
        trigger_px: float,
        cloid: str,
    ) -> dict[str, Any]:
        await self._ensure_asset_meta()
        sym = coin.upper()
        asset_id, sz_dec = self._require_asset(sym)
        order = {
            "a": asset_id,
            "b": close_is_buy,
            "p": _fmt_px(trigger_px * (1.02 if close_is_buy else 0.98)),
            "s": _fmt_sz(size, sz_dec),
            "r": True,
            "t": {
                "trigger": {
                    "isMarket": True,
                    "triggerPx": _fmt_px(trigger_px),
                    "tpsl": "sl",
                }
            },
            "c": cloid,
        }
        return await self._post_exchange({"type": "order", "orders": [order], "grouping": "na"})

    async def cancel_orders(self, cancels: list[tuple[str, int]]) -> dict[str, Any]:
        if not cancels:
            return {"status": "ok", "noop": True}
        await self._ensure_asset_meta()
        payload = []
        for coin, oid in cancels:
            asset_id, _ = self._require_asset(coin)
            payload.append({"a": asset_id, "o": int(oid)})
        return await self._post_exchange({"type": "cancel", "cancels": payload})


def snapshot_hash(obj: Any) -> str:
    raw = str(obj).encode("utf-8")
    return "sha256:" + hashlib.sha256(raw).hexdigest()[:32]

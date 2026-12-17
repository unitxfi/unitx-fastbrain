"""Configuration, tmpfs secret loading (read-then-unlink), and protocol allowlists."""
from __future__ import annotations

import os
from dataclasses import dataclass, field

# Top-20 high-liquidity Hyperliquid perpetual allowlist (blocks illiquid wash-trade attacks)
TOP20_LIQUID_PERPS: frozenset[str] = frozenset(
    {
        "BTC", "ETH", "SOL", "HYPE", "ARB", "OP", "AVAX", "LINK", "SUI", "DOGE",
        "XRP", "BNB", "ADA", "LTC", "AAVE", "UNI", "NEAR", "APT", "TIA", "WIF",
    }
)

# Official audited blue-chip DeFi pool contracts (Base / Arbitrum / Ethereum)
BLUECHIP_DEFI_CONTRACTS: dict[str, set[str]] = {
    "aave-v3": {
        "0xa238dd80c259a72e81d7e4664a9801593f98d1c5",  # Base Aave V3 Pool
        "0x794a61358d6845594f94dc1db02a252b5b4814ad",  # Arbitrum Aave V3 Pool
        "0x87870bca3f3fd6335c3f4ce8392d69350b4fa4e2",  # Ethereum Aave V3 Pool
    },
    "morpho": {
        "0xbbbbbbbbbb9cc5e90e3b3af64bdaf62c37eeffcb",  # Morpho Blue singleton (Base & Mainnet)
    },
    "pendle": {
        "0x888888888889758f76e7103c6cbf23abbf58f946",  # Pendle Router V4
    },
}

DEFAULT_BUILDER_ADDR = "0xa282e5ce5e6b127cd264e4775c80e7dab2ce7f91"
DEFAULT_BUILDER_FEE_BPS = 3
DEFAULT_UNITX_BASE_URL = "https://unitxfi.com"


def read_secret_from_env_or_tmpfs(env_key: str, file_env_key: str, unlink_file: bool = True) -> str:
    """Load secret strictly into RAM; when loaded from tmpfs file, unlink immediately."""
    secret_path = os.environ.get(file_env_key, "").strip()
    if secret_path and os.path.isfile(secret_path):
        with open(secret_path, "r", encoding="utf-8") as fh:
            secret = fh.read().strip()
        if unlink_file:
            try:
                os.unlink(secret_path)
            except OSError:
                pass
        return secret
    return os.environ.get(env_key, "").strip()


def read_combined_tmpfs_secrets(file_env_key: str = "UNITX_SECRET_FILE", unlink_file: bool = True) -> dict[str, str]:
    """Load combined JSON secrets from mode-0600 tmpfs file and immediately unlink from filesystem."""
    secret_path = os.environ.get(file_env_key, "").strip()
    if secret_path and os.path.isfile(secret_path):
        try:
            with open(secret_path, "r", encoding="utf-8") as fh:
                data = __import__("json").loads(fh.read())
            out = {str(k): str(v).strip() for k, v in (data.items() if isinstance(data, dict) else []) if v}
        except Exception:
            out = {}
        if unlink_file:
            try:
                os.unlink(secret_path)
            except OSError:
                pass
        return out
    return {}


@dataclass
class FastBrainConfig:
    wallet_address: str = ""
    agent_private_key: str = field(default="", repr=False)
    unitx_api_key: str = field(default="", repr=False)
    unitx_base_url: str = DEFAULT_UNITX_BASE_URL
    node_id: str = "local-dev"
    region: str = "local"
    strategy_id: str = "01_overnight_ratchet_shield"
    ipc_socket: str = ""
    feed_bus_dir: str = ""
    context_dir: str = ""
    shadow_strategy_path: str = ""
    expect_sha256: str = ""
    dry_run: bool = True
    builder_address: str = DEFAULT_BUILDER_ADDR
    builder_fee_bps: int = DEFAULT_BUILDER_FEE_BPS
    max_leverage: float = 2.0
    max_single_order_usd: float = 500.0
    max_open_holdings: int = 3
    hard_stop_pct: float = 1.8
    ratchet_stage1_trigger_pct: float = 0.8
    ratchet_stage1_lock_pct: float = 0.2
    ratchet_stage2_trigger_pct: float = 1.6
    ratchet_stage2_lock_pct: float = 0.9
    daily_max_drawdown_pct: float = 8.0
    daily_max_fee_burn_pct: float = 0.25
    fee_burn_profit_exemption_multiple: float = 3.0
    est_taker_fee_bps: float = 7.5
    tick_interval_secs: float = 5.0
    sandbox_timeout_ms: int = 50
    sandbox_max_consecutive_timeouts: int = 5
    telemetry_opt_in: bool = True

    @classmethod
    def from_env(cls) -> "FastBrainConfig":
        tmpfs_secrets = read_combined_tmpfs_secrets("UNITX_SECRET_FILE", unlink_file=True)
        agent_key = tmpfs_secrets.get("hl_agent_key") or read_secret_from_env_or_tmpfs("HL_AGENT_KEY", "HL_AGENT_KEY_FILE")
        api_key = tmpfs_secrets.get("unitx_api_key") or read_secret_from_env_or_tmpfs("UNITX_API_KEY", "UNITX_API_KEY_FILE", unlink_file=False)
        wallet = (os.environ.get("UNITX_WALLET_ADDRESS") or os.environ.get("UNITX_WALLET") or "").strip().lower()
        dry_run = os.environ.get("UNITX_DRY_RUN", "1").strip() not in ("0", "false", "False")
        if (not dry_run) and (not agent_key):
            raise RuntimeError(
                "FAIL_CLOSED: UNITX_DRY_RUN=0 requires hl_agent_key (refusing silent dry-run after container restart)"
            )
        return cls(
            wallet_address=wallet,
            agent_private_key=agent_key,
            unitx_api_key=api_key,
            unitx_base_url=os.environ.get("UNITX_BASE_URL", DEFAULT_UNITX_BASE_URL).rstrip("/"),
            node_id=os.environ.get("UNITX_NODE_ID", "local-dev").strip(),
            region=os.environ.get("UNITX_REGION", "edge" if os.environ.get("UNITX_IPC_SOCKET") else "local").strip(),
            strategy_id=os.environ.get("UNITX_STRATEGY", "01_overnight_ratchet_shield").strip() or "01_overnight_ratchet_shield",
            ipc_socket=os.environ.get("UNITX_IPC_SOCKET", "").strip(),
            feed_bus_dir=os.environ.get("UNITX_FEED_BUS_DIR", "").strip(),
            context_dir=os.environ.get("UNITX_CONTEXT_DIR", "").strip(),
            shadow_strategy_path=os.environ.get("UNITX_SHADOW_STRATEGY_PATH", "").strip(),
            expect_sha256=os.environ.get("UNITX_EXPECT_SHA256", "").strip(),
            dry_run=dry_run,
            builder_address=os.environ.get("UNITX_BUILDER_ADDRESS", DEFAULT_BUILDER_ADDR).strip().lower(),
            builder_fee_bps=max(0, min(10, int(os.environ.get("UNITX_BUILDER_FEE_BPS", str(DEFAULT_BUILDER_FEE_BPS))))),
            max_leverage=max(1.0, min(3.0, float(os.environ.get("UNITX_MAX_LEVERAGE", "2.0")))),
            max_single_order_usd=max(10.0, float(os.environ.get("UNITX_MAX_ORDER_USD", "500.0"))),
            max_open_holdings=max(1, min(10, int(os.environ.get("UNITX_MAX_HOLDINGS", "3")))),
            hard_stop_pct=max(0.5, min(10.0, float(os.environ.get("UNITX_HARD_STOP_PCT", "1.8")))),
            daily_max_drawdown_pct=max(1.0, min(25.0, float(os.environ.get("UNITX_DAILY_MAX_DD_PCT", "8.0")))),
            daily_max_fee_burn_pct=max(0.05, min(2.0, float(os.environ.get("UNITX_DAILY_MAX_FEE_BURN_PCT", "0.25")))),
            tick_interval_secs=max(1.0, float(os.environ.get("UNITX_TICK_SECS", "5.0"))),
            sandbox_timeout_ms=max(10, min(2000, int(os.environ.get("UNITX_SANDBOX_TIMEOUT_MS", "50")))),
            sandbox_max_consecutive_timeouts=max(1, min(20, int(os.environ.get("UNITX_SANDBOX_MAX_TIMEOUTS", "5")))),
            telemetry_opt_in=os.environ.get("TELEMETRY_OPT_IN", "1").strip() not in ("0", "false", "False"),
        )

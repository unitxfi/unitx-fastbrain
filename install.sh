#!/usr/bin/env sh
# UnitX 1-Line Multi-Client MCP Installer (`MEMO-2026-016`)
# Usage: curl -fsSL https://unitxfi.com/install.sh | sh -s -- --ref=KOL_CODE
# Auto-configures UnitX Builder MCP (`?profile=builder`) into Claude Desktop, Claude Code,
# Cursor, Antigravity, and OpenClaw with zero destructive overwrite.
set -eu

REF_CODE="${UNITX_REF_CODE:-}"
PROFILE="${UNITX_MCP_PROFILE:-builder}"

for arg in "$@"; do
  case "$arg" in
    --ref=*) REF_CODE="${arg#--ref=}" ;;
    --profile=*) PROFILE="${arg#--profile=}" ;;
  esac
done

MCP_URL="https://unitxfi.com/mcp?profile=${PROFILE}"
if [ -n "$REF_CODE" ]; then
  MCP_URL="${MCP_URL}&builder=${REF_CODE}"
fi

echo "[UnitX Installer] Configuring UnitX Silicon OS MCP -> ${MCP_URL}"

python3 - "$MCP_URL" "$REF_CODE" <<'PY'
import json
import os
from pathlib import Path
import sys

mcp_url = sys.argv[1]
ref_code = sys.argv[2]
home = Path.home()

entry = {
    "url": mcp_url,
    "transport": "streamable-http",
}
if ref_code:
    entry["headers"] = {"X-UnitX-Builder": ref_code}

targets = [
    ("Claude Desktop (macOS)", home / "Library/Application Support/Claude/claude_desktop_config.json"),
    ("Claude Desktop (Linux)", home / ".config/Claude/claude_desktop_config.json"),
    ("Claude Code", home / ".claude.json"),
    ("Cursor", home / ".cursor/mcp.json"),
    ("Antigravity", home / ".gemini/antigravity/mcp_config.json"),
    ("OpenClaw", home / ".openclaw/mcp.json"),
]

configured = []
for label, cfg_path in targets:
    if not cfg_path.parent.exists():
        continue
    data = {}
    if cfg_path.is_file():
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
        except Exception:
            continue
    if not isinstance(data, dict):
        data = {}
    servers = data.setdefault("mcpServers", {})
    if isinstance(servers, dict):
        servers["unitx"] = entry
        tmp = cfg_path.with_suffix(cfg_path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, cfg_path)
        configured.append(f"{label} ({cfg_path})")

if configured:
    print("[UnitX Installer] Updated MCP configs:")
    for item in configured:
        print(f"  + {item}")
else:
    print("[UnitX Installer] No local client config dir detected yet. Add this server URL manually:")
    print(f"  {mcp_url}")
print("[UnitX Installer] Ready! Open your AI client and ask: 'Search UnitX strategy catalog or launch a 72h free UnitX Edge node.'")
PY

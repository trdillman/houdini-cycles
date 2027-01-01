# SPDX-License-Identifier: Apache-2.0
"""Inventory a dedicated MCP stdio endpoint without launching or editing Houdini."""
from __future__ import annotations
import argparse
import json
from pathlib import Path

from houdini_mcp_stdio import HoudiniMcpStdio, McpCallError


def run(configuration: Path, output: Path) -> dict:
    output.mkdir(parents=True, exist_ok=False)
    receipt = {"gui_launched": False, "scene_mutated": False, "connected": False}
    with HoudiniMcpStdio(configuration, output, timeout=10) as mcp:
        receipt["initialize"] = mcp.request("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                                          "clientInfo": {"name": "cycles-artist-preflight", "version": "1"}})
        tools = mcp.request("tools/list")["tools"]
        (output / "tools.json").write_text(json.dumps(tools, indent=2), encoding="utf-8")
        receipt["tool_count"] = len(tools)
        receipt["required_tools_available"] = {name: any(t["name"] == name for t in tools)
                                                for name in ("session_status", "session_attach", "admin_exec_python")}
        try:
            receipt["session_status"] = mcp.call("session_status")
            receipt["connected"] = True
        except McpCallError as error:
            receipt["session_error"] = error.payload
    receipt["cleanup"] = mcp.cleanup
    (output / "mcp_preflight.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mcp-config", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    result = run(args.mcp_config, args.output_dir)
    print(json.dumps(result))
    raise SystemExit(0 if result["connected"] else 1)

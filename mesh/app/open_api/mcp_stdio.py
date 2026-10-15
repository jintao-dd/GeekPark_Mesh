"""本地 stdio MCP 代理：给 Cursor / Claude Desktop 用。

配置示例（对方机器）：
  {
    "mcpServers": {
      "mesh": {
        "command": "python",
        "args": ["-m", "app.open_api.mcp_stdio"],
        "env": {
          "MESH_OPEN_API_BASE": "https://mesh.geekpark.ai",
          "MESH_OPEN_API_KEY": "<发给对方的 key>"
        }
      }
    }
  }

工作目录需能 import app（或在 mesh/ 下执行）。
远程模式：把 JSON-RPC 转到 POST {BASE}/api/v1/open/mcp
本地模式：未设 BASE 时直连本机 DB（需 MESH_OPEN_API_KEYS + MESH_DB）。
"""
from __future__ import annotations

import json
import os
import sys
from typing import Any

import requests


def _remote_base() -> str:
    return (os.environ.get("MESH_OPEN_API_BASE") or "").rstrip("/")


def _api_key() -> str:
    return (os.environ.get("MESH_OPEN_API_KEY") or "").strip()


def _forward_remote(payload: Any) -> Any:
    base = _remote_base()
    key = _api_key()
    if not base or not key:
        return {
            "jsonrpc": "2.0",
            "id": payload.get("id") if isinstance(payload, dict) else None,
            "error": {
                "code": -32000,
                "message": "MESH_OPEN_API_BASE and MESH_OPEN_API_KEY required",
            },
        }
    url = f"{base}/api/v1/open/mcp"
    r = requests.post(
        url,
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        json=payload,
        timeout=60,
    )
    if r.status_code == 202:
        return None
    try:
        return r.json()
    except Exception:
        return {
            "jsonrpc": "2.0",
            "id": payload.get("id") if isinstance(payload, dict) else None,
            "error": {
                "code": -32000,
                "message": f"HTTP {r.status_code}: {(r.text or '')[:200]}",
            },
        }


def _handle_local(payload: Any) -> Any:
    from app import db
    from app.open_api import keys, mcp_protocol

    if not keys.open_api_enabled():
        return {
            "jsonrpc": "2.0",
            "id": payload.get("id") if isinstance(payload, dict) else None,
            "error": {"code": -32000, "message": "MESH_OPEN_API_KEYS unset"},
        }
    # 本地 stdio 默认用第一把配置 key 的 label（进程已在受信环境）
    rows = keys.configured_key_rows()
    first = next(iter(rows.values()), None)
    label = first.label if first else "local"
    note = first.note if first else ""
    return mcp_protocol.handle_payload(
        payload,
        con_factory=db.connect,
        principal_label=label,
        principal_note=note,
    )


def _dispatch(payload: Any) -> Any:
    if _remote_base():
        return _forward_remote(payload)
    return _handle_local(payload)


def main() -> None:
    """MCP stdio：按行读 JSON-RPC，写回 stdout。"""
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            err = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": "Parse error"},
            }
            sys.stdout.write(json.dumps(err, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            continue
        out = _dispatch(payload)
        if out is None:
            continue
        sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()

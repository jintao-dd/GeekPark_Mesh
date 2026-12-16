"""Resolve Vite-built Vue Island assets for Jinja (hashed via manifest).

If build output is missing, returns empty — SSR pages must still render.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

_ISLANDS_DIR = Path(__file__).resolve().parent.parent / "static" / "kg" / "islands"
_MANIFEST = _ISLANDS_DIR / ".vite" / "manifest.json"
# Vite 6 may write manifest at outDir root when configured; support both.
_MANIFEST_ALT = _ISLANDS_DIR / "manifest.json"


def _read_manifest() -> dict[str, Any]:
    for path in (_MANIFEST, _MANIFEST_ALT):
        if path.is_file():
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                return {}
    return {}


@lru_cache(maxsize=1)
def manifest() -> dict[str, Any]:
    return _read_manifest()


def clear_manifest_cache() -> None:
    manifest.cache_clear()


def island_entry(name: str) -> dict[str, Any]:
    """Return {js, css[]} absolute /static URLs for a named Vite entry, or empty."""
    man = manifest()
    if not man:
        return {"name": name, "js": "", "css": [], "ok": False}

    # Vite keys: "src/entries/smoke.ts" or "smoke"
    candidates = [
        f"src/entries/{name}.ts",
        f"src/entries/{name}.js",
        name,
        f"{name}.ts",
    ]
    chunk = None
    for key in candidates:
        if key in man:
            chunk = man[key]
            break
    if not chunk:
        # fuzzy: endswith
        for key, val in man.items():
            if key.endswith(f"/{name}.ts") or key.endswith(f"/{name}.js"):
                chunk = val
                break
    if not isinstance(chunk, dict) or not chunk.get("file"):
        return {"name": name, "js": "", "css": [], "ok": False}

    base = "/static/kg/islands/"
    css_files = chunk.get("css") or []
    return {
        "name": name,
        "js": base + str(chunk["file"]).lstrip("/"),
        "css": [base + str(c).lstrip("/") for c in css_files],
        "ok": True,
    }

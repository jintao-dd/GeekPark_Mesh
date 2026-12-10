"""Graph Island manifest / fallback contract (no live browser)."""

from pathlib import Path

from app.kg import islands as kg_islands


def test_graph_island_entry_resolves_after_build():
    kg_islands.clear_manifest_cache()
    entry = kg_islands.island_entry("graph")
    assert entry["ok"] is True, "run npm run build in frontend/kg-islands"
    assert entry["js"].startswith("/static/kg/islands/assets/graph-")
    assert entry["js"].endswith(".js")
    # hashed file must exist on disk
    rel = entry["js"].removeprefix("/static/kg/islands/")
    path = Path(__file__).resolve().parents[1] / "app" / "static" / "kg" / "islands" / rel
    assert path.is_file(), path


def test_unknown_island_entry_is_not_ok():
    kg_islands.clear_manifest_cache()
    entry = kg_islands.island_entry("does-not-exist-xyz")
    assert entry["ok"] is False
    assert entry["js"] == ""

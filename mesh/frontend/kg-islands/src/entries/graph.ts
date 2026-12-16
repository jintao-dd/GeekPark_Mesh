import "@/styles/tokens.css";
import "@/styles/motion.css";
import "@/features/graph/graph-explorer.css";
import GraphExplorerIsland from "@/islands/GraphExplorerIsland.vue";
import { mountIsland } from "@/lib/mount";
import type { GraphBootstrap } from "@/features/graph/types";

const ROOT_ID = "kg-island-graph";
const BOOTSTRAP_ID = "kgGraphBootstrap";
const LEGACY_FLAG = "data-kg-runtime";

function parseBootstrap(): GraphBootstrap {
  const el = document.getElementById(BOOTSTRAP_ID);
  if (!el) {
    return { graph: { nodes: [], edges: [], meta: {} }, kinds: [] };
  }
  try {
    return JSON.parse(el.textContent || "{}") as GraphBootstrap;
  } catch {
    console.error("[Mesh KG Islands] invalid bootstrap JSON");
    return { graph: { nodes: [], edges: [], meta: {} }, kinds: [] };
  }
}

function parseKindColors(): Record<string, string> {
  const el = document.getElementById("kgKindColors");
  if (!el) return {};
  try {
    return JSON.parse(el.textContent || "{}") as Record<string, string>;
  } catch {
    return {};
  }
}

function alreadyLegacy(): boolean {
  return document.querySelector(`[${LEGACY_FLAG}="legacy"]`) != null;
}

function boot() {
  // Mutual exclusion: never init island if legacy ESM owns the page
  if (alreadyLegacy() || (window as unknown as { MeshKgExplorer?: unknown }).MeshKgExplorer) {
    console.warn("[Mesh KG Islands] legacy explorer active; skip island mount");
    return;
  }

  const el = document.getElementById(ROOT_ID);
  if (!el) {
    console.warn(`[Mesh KG Islands] #${ROOT_ID} not found`);
    return;
  }

  // Mark early so a late legacy script would see island ownership
  el.setAttribute(LEGACY_FLAG, "island");
  document.documentElement.setAttribute("data-kg-graph-runtime", "island");

  const bootstrap = parseBootstrap();
  const kindColors = parseKindColors();
  mountIsland(el, GraphExplorerIsland, { bootstrap, kindColors });
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", boot, { once: true });
} else {
  boot();
}

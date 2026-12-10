import "@/styles/tokens.css";
import "@/styles/motion.css";
import SmokeIsland from "@/islands/SmokeIsland.vue";
import { mountIsland } from "@/lib/mount";

const ROOT_ID = "kg-island-smoke";

function boot() {
  const el = document.getElementById(ROOT_ID);
  if (!el) {
    console.warn(`[Mesh KG Islands] #${ROOT_ID} not found`);
    return;
  }
  mountIsland(el, SmokeIsland);
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", boot, { once: true });
} else {
  boot();
}

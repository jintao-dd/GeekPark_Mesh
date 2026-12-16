/** Shared helpers for Mesh KG graph modules. */

export function escapeHtml(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

export function prefersReducedMotion() {
  try {
    return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  } catch (_) {
    return false;
  }
}

export function parseJsonScript(el) {
  if (!el) return null;
  try {
    return JSON.parse(el.textContent || "{}");
  } catch (_) {
    return null;
  }
}

export function qs(name, url) {
  try {
    return new URL(url || window.location.href).searchParams.get(name) || "";
  } catch (_) {
    return "";
  }
}

export function formatPct(n) {
  const v = Number(n);
  if (!Number.isFinite(v)) return "—";
  return `${Math.round(v * 100)}%`;
}

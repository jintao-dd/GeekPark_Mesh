/** Unified motion helpers for Mesh KG Islands. */

export const motion = {
  micro: "var(--kg-motion-micro, 120ms)",
  ui: "var(--kg-motion-ui, 220ms)",
  panel: "var(--kg-motion-panel, 300ms)",
  camera: "var(--kg-motion-camera, 400ms)",
  ease: "var(--kg-ease, cubic-bezier(0.22, 1, 0.36, 1))",
  easeOut: "var(--kg-ease-out, cubic-bezier(0.16, 1, 0.3, 1))",
} as const;

export function prefersReducedMotion(): boolean {
  try {
    return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  } catch {
    return false;
  }
}

/** Distance-scaled camera duration in ms (graph island will reuse). */
export function cameraDurationMs(distancePx: number): number {
  if (prefersReducedMotion()) return 1;
  return Math.max(280, Math.min(520, 260 + distancePx * 0.35));
}

export type TransitionName = "kg-m-fade" | "kg-m-drawer" | "kg-m-modal";

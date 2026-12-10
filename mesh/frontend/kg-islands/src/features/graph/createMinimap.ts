/** Lightweight overview map (parity with static/kg/graph/minimap.js). */

import type { CytoscapeEngine } from "./createCytoscapeEngine";

export interface MinimapHandle {
  redraw: () => void;
  bind: () => void;
  destroy: () => void;
  sizeCanvas: () => void;
}

export function createMinimap(
  canvas: HTMLCanvasElement | null,
  engine: CytoscapeEngine,
): MinimapHandle {
  if (!canvas) {
    return { redraw() {}, bind() {}, destroy() {}, sizeCanvas() {} };
  }
  const ctx = canvas.getContext("2d");
  let raf = 0;
  let bound = false;

  function sizeCanvas() {
    if (!ctx) return;
    const rect = canvas!.getBoundingClientRect();
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas!.width = Math.max(1, Math.floor(rect.width * dpr));
    canvas!.height = Math.max(1, Math.floor(rect.height * dpr));
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }

  function redrawNow() {
    const cy = engine.getCy();
    const w = canvas!.clientWidth;
    const h = canvas!.clientHeight;
    if (!ctx || !w || !h) return;
    ctx.clearRect(0, 0, w, h);
    ctx.fillStyle = "rgba(12, 18, 16, 0.92)";
    ctx.fillRect(0, 0, w, h);

    if (!cy || cy.nodes().empty()) {
      ctx.fillStyle = "rgba(232,240,236,0.35)";
      ctx.font = "11px Switzer, sans-serif";
      ctx.fillText("无节点", 10, 22);
      return;
    }

    const bb = cy.elements().boundingBox();
    const pad = 18;
    const bw = Math.max(1, bb.w);
    const bh = Math.max(1, bb.h);
    const scale = Math.min((w - pad * 2) / bw, (h - pad * 2) / bh);
    const ox = pad + (w - pad * 2 - bw * scale) / 2 - bb.x1 * scale;
    const oy = pad + (h - pad * 2 - bh * scale) / 2 - bb.y1 * scale;

    ctx.strokeStyle = "rgba(180,210,190,0.28)";
    ctx.lineWidth = 1;
    cy.edges().forEach((e) => {
      if (e.style("display") === "none") return;
      const s = e.source().position();
      const t = e.target().position();
      ctx.beginPath();
      ctx.moveTo(ox + s.x * scale, oy + s.y * scale);
      ctx.lineTo(ox + t.x * scale, oy + t.y * scale);
      ctx.stroke();
    });

    cy.nodes().forEach((n) => {
      if (n.style("display") === "none") return;
      const p = n.position();
      const r = Math.max(2.2, (Number(n.data("size")) || 24) * scale * 0.22);
      ctx.beginPath();
      ctx.fillStyle = String(n.data("color") || "#9AA59C");
      ctx.globalAlpha = n.hasClass("faded") ? 0.25 : 0.95;
      ctx.arc(ox + p.x * scale, oy + p.y * scale, r, 0, Math.PI * 2);
      ctx.fill();
      ctx.globalAlpha = 1;
    });

    const extent = cy.extent();
    ctx.strokeStyle = "rgba(198, 226, 168, 0.85)";
    ctx.lineWidth = 1.2;
    ctx.strokeRect(
      ox + extent.x1 * scale,
      oy + extent.y1 * scale,
      (extent.x2 - extent.x1) * scale,
      (extent.y2 - extent.y1) * scale,
    );
  }

  function schedule() {
    if (raf) cancelAnimationFrame(raf);
    raf = requestAnimationFrame(() => {
      raf = 0;
      redrawNow();
    });
  }

  function bind() {
    if (bound) return;
    const cy = engine.getCy();
    if (!cy) return;
    sizeCanvas();
    cy.on("pan zoom position add remove", schedule);
    bound = true;
    schedule();
  }

  function destroy() {
    const cy = engine.getCy();
    if (cy && bound) {
      try {
        cy.off("pan zoom position add remove", schedule);
      } catch {
        /* ignore */
      }
    }
    bound = false;
    if (raf) cancelAnimationFrame(raf);
  }

  sizeCanvas();
  window.addEventListener("resize", () => {
    sizeCanvas();
    schedule();
  });

  return { redraw: schedule, bind, destroy, sizeCanvas };
}

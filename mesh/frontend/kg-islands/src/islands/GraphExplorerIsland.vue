<script setup lang="ts">
import type { EdgeSingular, EventHandler, EventObject, NodeSingular } from "cytoscape";
import {
  computed,
  nextTick,
  onBeforeUnmount,
  onMounted,
  ref,
  watch,
} from "vue";
import KgInspector from "@/features/inspector/KgInspector.vue";
import { createInspectorController } from "@/features/inspector/useInspector";
import type { InspectorActions } from "@/features/inspector/inspectorTypes";
import GraphToolbar from "@/features/graph/GraphToolbar.vue";
import GraphHoverCard from "@/features/graph/GraphHoverCard.vue";
import GraphStatusToast from "@/features/graph/GraphStatusToast.vue";
import GraphEmptyOverlay from "@/features/graph/GraphEmptyOverlay.vue";
import { fetchNeighbors, fetchRelation } from "@/features/graph/graphApi";
import { summarizeGraph } from "@/features/graph/graphTheme";
import { useCytoscapeEngine } from "@/features/graph/useCytoscapeEngine";
import { createMinimap, type MinimapHandle } from "@/features/graph/createMinimap";
import type {
  EntityDetailDTO,
  GraphBootstrap,
  GraphPayload,
  LayoutName,
  RelationDetailDTO,
} from "@/features/graph/types";
import { createGraphSession } from "@/stores/graphSession";

const props = defineProps<{
  bootstrap: GraphBootstrap;
  kindColors?: Record<string, string>;
}>();

const explorerEl = ref<HTMLElement | null>(null);
const cyEl = ref<HTMLElement | null>(null);
const minimapEl = ref<HTMLCanvasElement | null>(null);
const enterPulse = ref(false);

const session = createGraphSession();
const inspector = createInspectorController();
const inspectorTarget = inspector.target;
const inspectorHistory = inspector.history;
const { engine, mount: mountEngine, destroy: destroyEngine } = useCytoscapeEngine();

let minimap: MinimapHandle | null = null;
let initialPayload: GraphPayload = props.bootstrap.graph || { nodes: [], edges: [] };

const kinds = computed(() => props.bootstrap.kinds || []);
const edgeTypes = computed(() => props.bootstrap.edgeTypes || []);
const kindColors = computed(() => props.kindColors || props.bootstrap.kindColors || {});

const pathChip = computed(() => {
  if (session.raw.mode !== "path") return "";
  if (!session.raw.path.a) return "路径模式 · 选择起点";
  if (!session.raw.path.b) return "路径模式 · 再选终点";
  return "路径计算中…";
});

const modeLabel = computed(() => {
  if (session.raw.mode === "path") return "Path";
  if (session.raw.mode === "busy") return "Busy";
  return "Navigate";
});

const liveNodes = ref(0);
const derivedNodes = ref(0);

function syncProvenanceCounts(nodes: { source?: string }[]) {
  liveNodes.value = nodes.filter((n) => n.source === "live").length;
  derivedNodes.value = nodes.filter((n) => n.source === "derived").length;
}

const inspectorEyebrow = computed(() => {
  const t = inspectorTarget.value;
  if (t.kind === "entity") return "Entity";
  if (t.kind === "relation") return "Relation";
  if (t.kind === "evidence") return "Evidence";
  if (t.kind === "overview") return "Overview";
  return "Inspector";
});

const inspectorTitle = computed(() => {
  const t = inspectorTarget.value;
  if (t.kind === "entity") return t.data?.name || t.id || "实体";
  if (t.kind === "relation") return t.data?.title || t.data?.type_label || "关系";
  if (t.kind === "overview") return "知识检查器";
  if (t.kind === "evidence") return "证据";
  return "知识检查器";
});

function pulseInspector() {
  enterPulse.value = false;
  void nextTick(() => {
    enterPulse.value = true;
  });
}

function refreshOverview() {
  const eng = engine.value;
  if (!eng) {
    const summary = summarizeGraph(initialPayload);
    syncProvenanceCounts(initialPayload.nodes || []);
    inspector.showOverview(summary);
    return;
  }
  const snap = eng.snapshot();
  const summary = summarizeGraph({
    nodes: snap.nodes,
    edges: snap.edges,
    meta: {
      ...(initialPayload.meta || {}),
      ...(snap.meta || {}),
      live_nodes: snap.nodes.filter((n) => n.source === "live").length,
      derived_nodes: snap.nodes.filter((n) => n.source === "derived").length,
    },
  });
  session.setCounts(summary.nodeCount, summary.edgeCount);
  syncProvenanceCounts(snap.nodes);
  inspector.showOverview(summary);
  pulseInspector();
}

function nodeSeedFromCy(node: NodeSingular): Partial<EntityDetailDTO> {
  const meta = (node.data("meta") || {}) as Partial<EntityDetailDTO>;
  return {
    ...meta,
    id: node.id(),
    name: meta.name || String(node.data("label") || node.id()),
    kind: meta.kind || String(node.data("kind") || ""),
    degree: meta.degree ?? Number(node.data("degree") || 0),
  };
}

function edgeSeedFromCy(edge: EdgeSingular): Partial<RelationDetailDTO> {
  const meta = (edge.data("meta") || {}) as Record<string, unknown>;
  return {
    id: edge.id(),
    title: String(meta.title || ""),
    type: String(meta.type || edge.data("type") || ""),
    type_label: String(meta.type_label || edge.data("label") || ""),
    source_entity: String(meta.source || edge.data("source") || ""),
    target_entity: String(meta.target || edge.data("target") || ""),
    source_name: String(meta.source_name || ""),
    target_name: String(meta.target_name || ""),
    confidence: Number(meta.confidence ?? edge.data("confidence") ?? 0),
    weak: !!(meta.weak ?? edge.data("weak")),
    issue: String(meta.issue || ""),
    issue_slug: String(meta.issue || meta.issue_slug || ""),
    issue_label: String(meta.issue_label || ""),
    body: String(meta.body || ""),
    evidence: (meta.evidence as RelationDetailDTO["evidence"]) || [],
    item_ids: (meta.item_ids as RelationDetailDTO["item_ids"]) || [],
    provenance_ok: (meta.provenance_ok as boolean | null | undefined) ?? null,
    source: String(meta.data_source || "derived"),
  };
}

async function selectNode(node: NodeSingular) {
  const eng = engine.value;
  if (!eng) return;
  session.setSelection({ nodeId: node.id(), edgeId: null });
  eng.focusNode(node);
  session.setHover(null);
  await inspector.openEntity(node.id(), {
    source: "graph-node",
    seed: nodeSeedFromCy(node),
  });
  pulseInspector();
}

async function selectEdge(edge: EdgeSingular) {
  const eng = engine.value;
  if (!eng) return;
  session.setSelection({ edgeId: edge.id(), nodeId: null });
  eng.focusEdge(edge);
  session.setHover(null);
  await inspector.openRelation(edge.id(), {
    source: "graph-edge",
    seed: edgeSeedFromCy(edge),
  });
  pulseInspector();
}

async function expandNode(id: string) {
  const eng = engine.value;
  const cy = eng?.getCy();
  if (!id || !eng || !cy || session.raw.mode === "busy") return;
  // Preserve selection across busy
  const keptNode = session.raw.selection.nodeId;
  session.enterBusy("拉取邻域…");
  try {
    const res = await fetchNeighbors(id);
    const stats = eng.mergeNeighborhood(res);
    session.leaveBusy();
    session.setCounts(cy.nodes().length, cy.edges().length);
    minimap?.redraw();
    if (keptNode) session.setSelection({ nodeId: keptNode });
    const node = cy.getElementById(id);
    if (node.nonempty()) await selectNode(node as NodeSingular);
    session.setStatus(
      stats.addedNodes || stats.addedEdges
        ? `展开 +${stats.addedNodes} / +${stats.addedEdges}（位置保持稳定）`
        : "邻域已在画布中",
    );
  } catch (err) {
    session.leaveBusy();
    const msg = err instanceof Error ? err.message : String(err);
    inspector.showError("entity", id, `展开失败：${msg}`);
  }
}

function collapseNode(id: string) {
  const eng = engine.value;
  if (!eng) return;
  const r = eng.collapseNode(id);
  session.setStatus(r.note || (r.removed ? `已折叠 ${r.removed} 个节点` : "无可折叠节点"));
  const cy = eng.getCy();
  if (cy) session.setCounts(cy.nodes().length, cy.edges().length);
  refreshOverview();
  const node = cy?.getElementById(id);
  if (node && node.nonempty()) void selectNode(node as NodeSingular);
}

function handleNodeTap(node: NodeSingular) {
  const eng = engine.value;
  if (!eng) return;
  if (session.raw.mode === "busy") return;

  if (session.raw.mode === "path") {
    if (!session.raw.path.a || (session.raw.path.a && session.raw.path.b)) {
      session.setPathA(node.id());
      eng.clearFocus();
      node.addClass("path-end pulse");
      session.setStatus("已选起点");
      return;
    }
    session.setPathB(node.id());
    const res = eng.highlightPath(session.raw.path.a, node.id());
    if (!res.ok) {
      session.setStatus("无连通路径，请重选终点");
      session.raw.path.b = null;
      return;
    }
    session.setStatus(`路径 ${res.hops} 跳 · ${res.edges} 边`);
    session.enterNavigate();
    return;
  }

  void selectNode(node);
}

function bindCyEvents() {
  const eng = engine.value;
  const cy = eng?.getCy();
  if (!eng || !cy) return;

  eng.on("tap", "node", ((evt: EventObject) => {
    handleNodeTap(evt.target as NodeSingular);
  }) as EventHandler);

  eng.on("tap", "edge", ((evt: EventObject) => {
    if (session.raw.mode === "path" || session.raw.mode === "busy") return;
    void selectEdge(evt.target as EdgeSingular);
  }) as EventHandler);

  eng.on("tap", null, ((evt: EventObject) => {
    if (evt.target !== cy) return;
    if (session.raw.mode === "path" || session.raw.mode === "busy") return;
    session.setHover(null);
    session.clearSelection();
    eng.clearFocus();
    refreshOverview();
  }) as EventHandler);

  eng.on("mouseover", "node", ((evt: EventObject) => {
    if (session.raw.mode !== "navigate") return;
    const n = evt.target as NodeSingular;
    const meta = (n.data("meta") || {}) as EntityDetailDTO;
    const pos = n.renderedPosition();
    const stage = cyEl.value?.parentElement;
    if (!stage) return;
    const rect = stage.getBoundingClientRect();
    const x = Math.min(rect.width - 180, Math.max(12, pos.x + 14));
    const y = Math.min(rect.height - 80, Math.max(12, pos.y + 14));
    session.setHover({
      nodeId: n.id(),
      x,
      y,
      label: String(meta.name || n.data("label") || ""),
      meta: `${meta.kind_label || meta.kind || ""} · 度 ${meta.degree ?? n.data("degree") ?? 0} · ${meta.source || ""}`,
    });
    if (!n.hasClass("pulse")) n.connectedEdges().addClass("hover");
  }) as EventHandler);

  eng.on("mouseout", "node", ((evt: EventObject) => {
    session.setHover(null);
    (evt.target as NodeSingular).connectedEdges().removeClass("hover");
  }) as EventHandler);

  eng.on("mousemove", "node", ((evt: EventObject) => {
    if (!session.raw.hover) return;
    const n = evt.target as NodeSingular;
    const pos = n.renderedPosition();
    const stage = cyEl.value?.parentElement;
    if (!stage) return;
    const rect = stage.getBoundingClientRect();
    session.setHover({
      ...session.raw.hover,
      x: Math.min(rect.width - 180, Math.max(12, pos.x + 14)),
      y: Math.min(rect.height - 80, Math.max(12, pos.y + 14)),
    });
  }) as EventHandler);
}

const inspectorActions: InspectorActions = {
  onExpandEntity: (id) => void expandNode(id),
  onCollapseEntity: (id) => collapseNode(id),
  onOpenRelation: async (rid) => {
    const eng = engine.value;
    const cy = eng?.getCy();
    const ed = cy?.getElementById(rid);
    if (ed && ed.nonempty()) {
      await selectEdge(ed as EdgeSingular);
      return;
    }
    try {
      const res = await fetchRelation(rid);
      if (res?.relation) {
        await inspector.openRelation(rid, {
          source: "graph-edge",
          seed: res.relation,
          fetch: false,
        });
        pulseInspector();
      }
    } catch (err) {
      inspector.showError(
        "relation",
        rid,
        err instanceof Error ? err.message : "relation_not_found",
      );
    }
  },
  onOpenEntity: (id) => {
    const cy = engine.value?.getCy();
    const n = cy?.getElementById(id);
    if (n && n.nonempty()) void selectNode(n as NodeSingular);
  },
  onHighlightRelation: (id) => {
    engine.value?.focusEdge(id);
  },
  onPathEnds: (a, b) => {
    const res = engine.value?.highlightPath(a, b);
    session.setStatus(
      res?.ok ? `路径 ${res.hops} 跳 · ${res.edges} 边` : "两端无连通路径",
    );
  },
  onFocusHistory: (id) => {
    const cy = engine.value?.getCy();
    const n = cy?.getElementById(id);
    if (n && n.nonempty()) void selectNode(n as NodeSingular);
  },
};

function onSearch() {
  const eng = engine.value;
  if (!eng || session.raw.mode === "busy") return;
  const hits = eng.searchNodes(session.raw.searchQuery);
  if (hits && hits.length) {
    session.enterNavigate();
    void selectNode(hits[0] as NodeSingular);
    session.setStatus(`定位 · ${hits[0].data("label")}`);
  } else {
    session.setStatus("未找到匹配实体");
  }
}

function onFit() {
  engine.value?.fit();
  session.setStatus("已适配");
}

function applyFilters() {
  engine.value?.applyFilters({
    kind: session.raw.kindFilter,
    relType: session.raw.relFilter,
  });
  minimap?.redraw();
}

function onLayout(name: LayoutName) {
  if (session.raw.mode === "busy") return;
  session.raw.layout = name;
  engine.value?.runLayout(name);
  session.setStatus(`布局 · ${name}`);
}

function onExpandSelected() {
  const id = session.raw.selection.nodeId;
  if (!id) {
    const pulse = engine.value?.getCy()?.nodes(".pulse");
    if (pulse && pulse.length) {
      void expandNode(pulse[0].id());
      return;
    }
    session.setStatus("请先选中节点");
    return;
  }
  void expandNode(id);
}

function onCollapseSelected() {
  const id = session.raw.selection.nodeId;
  if (!id) {
    session.setStatus("请先选中中心节点");
    return;
  }
  collapseNode(id);
}

function onClearFocus() {
  session.enterNavigate({ clearSelection: true });
  session.setHover(null);
  engine.value?.clearFocus();
  refreshOverview();
  session.setStatus("焦点已重置");
}

async function onFullscreen() {
  const el = explorerEl.value;
  if (!el) return;
  try {
    if (!document.fullscreenElement) {
      await el.requestFullscreen();
      el.classList.add("is-fullscreen");
    } else {
      await document.exitFullscreen();
    }
  } catch {
    el.classList.toggle("is-fullscreen");
  }
  setTimeout(() => {
    engine.value?.resize();
    engine.value?.fit();
    minimap?.sizeCanvas();
    minimap?.redraw();
  }, 90);
}

function onFullscreenChange() {
  if (!document.fullscreenElement) explorerEl.value?.classList.remove("is-fullscreen");
  engine.value?.resize();
  minimap?.redraw();
}

function onNavToggle() {
  if (window.matchMedia("(max-width: 900px)").matches) {
    document.body.classList.toggle("kg-nav-open");
  } else {
    document.body.classList.toggle("kg-collapsed");
    try {
      localStorage.setItem(
        "mesh_kg_collapsed",
        document.body.classList.contains("kg-collapsed") ? "1" : "0",
      );
    } catch {
      /* ignore */
    }
  }
}

function qsFocus(): string {
  try {
    return new URL(window.location.href).searchParams.get("focus") || "";
  } catch {
    return "";
  }
}

function qsEdge(): string {
  try {
    return new URL(window.location.href).searchParams.get("edge") || "";
  } catch {
    return "";
  }
}

watch(
  () => [session.raw.kindFilter, session.raw.relFilter],
  () => applyFilters(),
);

onMounted(() => {
  if (!cyEl.value) return;
  initialPayload = props.bootstrap.graph || { nodes: [], edges: [] };
  session.raw.kindFilter = (props.bootstrap.kindsSelected || [])[0] || "";
  session.raw.relFilter = (props.bootstrap.relTypesSelected || [])[0] || "";

  if (!(initialPayload.nodes || []).length) {
    session.setStage("empty", "暂无图谱数据。请先上线含关系卡的周报。");
    inspector.showOverview(summarizeGraph(initialPayload));
    return;
  }

  try {
    mountEngine(cyEl.value, initialPayload);
  } catch (err) {
    session.setStage(
      "error",
      `初始化失败：${err instanceof Error ? err.message : String(err)}`,
    );
    return;
  }

  session.setCounts(
    initialPayload.meta?.node_count ?? (initialPayload.nodes || []).length,
    initialPayload.meta?.edge_count ?? (initialPayload.edges || []).length,
  );
  syncProvenanceCounts(initialPayload.nodes || []);
  refreshOverview();
  bindCyEvents();
  if (minimapEl.value && engine.value) {
    minimap = createMinimap(minimapEl.value, engine.value);
    minimap.bind();
  }
  applyFilters();

  const focusId = props.bootstrap.focus || qsFocus() || initialPayload.meta?.focus || "";
  const edgeId = qsEdge();
  if (edgeId) {
    const edge = engine.value?.getCy()?.getElementById(edgeId);
    if (edge && edge.nonempty() && edge.isEdge()) void selectEdge(edge as EdgeSingular);
    else if (focusId) {
      const node = engine.value?.getCy()?.getElementById(focusId);
      if (node && node.nonempty()) void selectNode(node as NodeSingular);
      else session.setStatus("深链边/节点不在子图");
    } else {
      session.setStatus("深链边不在子图");
    }
  } else if (focusId) {
    const node = engine.value?.getCy()?.getElementById(focusId);
    if (node && node.nonempty()) void selectNode(node as NodeSingular);
    else session.setStatus("深链节点不在子图");
  }

  document.addEventListener("fullscreenchange", onFullscreenChange);
  window.addEventListener(
    "pagehide",
    () => {
      minimap?.destroy();
      destroyEngine();
    },
    { once: true },
  );
});

onBeforeUnmount(() => {
  document.removeEventListener("fullscreenchange", onFullscreenChange);
  minimap?.destroy();
  minimap = null;
  destroyEngine();
});
</script>

<template>
  <section
    ref="explorerEl"
    class="kgx kgx--v2"
    id="kgExplorer"
    data-kgx
    data-kg-runtime="island"
    aria-label="Mesh KG Spatial Explorer"
  >
    <div
      class="kgx-stage"
      :class="{
        'is-empty': session.raw.stage === 'empty',
        'is-loading': session.raw.stage === 'loading',
        'is-error': session.raw.stage === 'error',
      }"
      id="kgStage"
    >
      <div ref="cyEl" id="kgCy" role="img" aria-label="知识图谱空间画布" />

      <header class="kgx-chrome">
        <div class="kgx-identity">
          <button
            type="button"
            class="kgx-iconbtn"
            title="导航"
            aria-label="切换导航"
            @click="onNavToggle"
          >
            <svg viewBox="0 0 24 24" width="16" height="16">
              <path d="M4 7h16M4 12h10M4 17h16" fill="none" stroke="currentColor" stroke-width="1.7" />
            </svg>
          </button>
          <div>
            <div class="kgx-kicker">Spatial Intelligence</div>
            <h1>图谱探索</h1>
          </div>
        </div>
        <div class="kgx-metrics" aria-label="子图规模">
          <div><strong>{{ session.raw.nodeCount }}</strong><span>nodes</span></div>
          <div><strong>{{ session.raw.edgeCount }}</strong><span>edges</span></div>
          <div class="is-live"><strong>{{ liveNodes }}</strong><span>live</span></div>
          <div><strong>{{ derivedNodes }}</strong><span>derived</span></div>
        </div>
      </header>

      <div
        class="kgx-mode"
        :class="{
          'is-path': session.raw.mode === 'path',
          'is-busy': session.raw.mode === 'busy',
        }"
        aria-live="polite"
      >
        {{ modeLabel }}
      </div>

      <GraphToolbar
        :search-query="session.raw.searchQuery"
        :kind-filter="session.raw.kindFilter"
        :rel-filter="session.raw.relFilter"
        :layout="session.raw.layout"
        :path-on="session.raw.mode === 'path'"
        :kinds="kinds"
        :edge-types="edgeTypes"
        :busy="session.raw.mode === 'busy'"
        @update:search-query="session.raw.searchQuery = $event"
        @update:kind-filter="session.raw.kindFilter = $event"
        @update:rel-filter="session.raw.relFilter = $event"
        @search="onSearch"
        @layout="onLayout"
        @expand="onExpandSelected"
        @collapse="onCollapseSelected"
        @path="session.togglePath()"
        @fit="onFit"
        @clear="onClearFocus"
        @fullscreen="onFullscreen"
      />

      <div class="kgx-pathchip" :hidden="!pathChip">{{ pathChip }}</div>
      <GraphStatusToast :message="session.raw.status" />

      <GraphHoverCard
        :visible="!!session.raw.hover"
        :x="session.raw.hover?.x || 0"
        :y="session.raw.hover?.y || 0"
        :title="session.raw.hover?.label || ''"
        :meta="session.raw.hover?.meta || ''"
      />

      <canvas
        ref="minimapEl"
        id="kgMinimap"
        class="kgx-minimap"
        width="160"
        height="104"
        aria-label="缩略图"
      />
      <div class="kgx-hint">滚轮缩放 · 拖拽平移 · 悬停预览 · 点击聚焦</div>

      <GraphEmptyOverlay :state="session.raw.stage" :message="session.raw.stageMessage" />
    </div>

    <aside class="kgx-inspector" id="kgInspector" aria-label="知识检查器">
      <div class="kgx-inspector-inner">
        <header class="kgx-insp-head">
          <div class="eyebrow">{{ inspectorEyebrow }}</div>
          <h2>{{ inspectorTitle }}</h2>
          <p class="sub">统一检查器 · 图谱与列表共用契约</p>
        </header>
        <KgInspector
          :target="inspectorTarget"
          :history="inspectorHistory"
          :actions="inspectorActions"
          :enter-class="enterPulse"
        />
        <div class="kgx-legend">
          <div class="kgx-legend-h">图例</div>
          <div class="kg-legend-grid">
            <span
              v-for="(c, k) in kindColors"
              :key="k"
              class="kg-legend-item"
            >
              <i :style="{ background: c }" />{{ k }}
            </span>
          </div>
          <p class="kg-footnote">边 derived · 虚线弱关系 · 标签按需显现</p>
        </div>
      </div>
    </aside>
  </section>
</template>

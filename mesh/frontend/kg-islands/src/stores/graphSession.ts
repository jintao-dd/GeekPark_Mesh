/**
 * Explicit graph session state (Composition API / reactive module).
 * Pinia deferred until cross-island sharing is required.
 *
 * Mode transitions:
 *   navigate → path   (user toggles path tool)
 *   path → navigate   (path complete / cancel / clear)
 *   navigate|path → busy  (expand / neighbors fetch)
 *   busy → previous mode (after fetch settles; default navigate)
 *
 * selection is independent of mode and must survive async busy cycles.
 */

import { computed, reactive, readonly } from "vue";
import type { GraphMode, LayoutName } from "@/features/graph/types";

export interface GraphSelection {
  nodeId: string | null;
  edgeId: string | null;
}

export interface PathPick {
  a: string | null;
  b: string | null;
}

export interface GraphSessionState {
  mode: GraphMode;
  /** Mode to restore after busy completes */
  modeBeforeBusy: GraphMode | null;
  selection: GraphSelection;
  path: PathPick;
  layout: LayoutName;
  kindFilter: string;
  relFilter: string;
  searchQuery: string;
  status: string;
  stage: "idle" | "loading" | "error" | "empty";
  stageMessage: string;
  hover: { nodeId: string | null; x: number; y: number; label: string; meta: string } | null;
  nodeCount: number;
  edgeCount: number;
}

function createInitial(): GraphSessionState {
  return {
    mode: "navigate",
    modeBeforeBusy: null,
    selection: { nodeId: null, edgeId: null },
    path: { a: null, b: null },
    layout: "cose",
    kindFilter: "",
    relFilter: "",
    searchQuery: "",
    status: "",
    stage: "idle",
    stageMessage: "",
    hover: null,
    nodeCount: 0,
    edgeCount: 0,
  };
}

export function createGraphSession() {
  const state = reactive<GraphSessionState>(createInitial());
  let statusTimer = 0;

  const mode = computed(() => state.mode);
  const selection = computed(() => state.selection);
  const isBusy = computed(() => state.mode === "busy");
  const isPath = computed(() => state.mode === "path");

  function setStatus(text: string, ms = 2600) {
    state.status = text;
    window.clearTimeout(statusTimer);
    if (!text) return;
    statusTimer = window.setTimeout(() => {
      state.status = "";
    }, ms);
  }

  function clearTransientUi() {
    state.hover = null;
  }

  function setSelection(sel: Partial<GraphSelection>) {
    if ("nodeId" in sel) state.selection.nodeId = sel.nodeId ?? null;
    if ("edgeId" in sel) state.selection.edgeId = sel.edgeId ?? null;
  }

  function clearSelection() {
    state.selection.nodeId = null;
    state.selection.edgeId = null;
  }

  /** Enter navigate; clears path picks but keeps selection unless asked. */
  function enterNavigate(opts: { clearSelection?: boolean } = {}) {
    state.mode = "navigate";
    state.modeBeforeBusy = null;
    state.path.a = null;
    state.path.b = null;
    clearTransientUi();
    if (opts.clearSelection) clearSelection();
  }

  function enterPath() {
    if (state.mode === "busy") return false;
    state.mode = "path";
    state.path.a = null;
    state.path.b = null;
    clearTransientUi();
    return true;
  }

  function togglePath() {
    if (state.mode === "path") {
      enterNavigate();
      setStatus("路径探索关闭");
      return false;
    }
    const ok = enterPath();
    if (ok) setStatus("路径探索开启");
    return ok;
  }

  function setPathA(id: string) {
    state.path.a = id;
    state.path.b = null;
  }

  function setPathB(id: string) {
    state.path.b = id;
  }

  function enterBusy(message = "") {
    if (state.mode !== "busy") {
      state.modeBeforeBusy = state.mode === "path" ? "navigate" : state.mode;
    }
    state.mode = "busy";
    if (message) {
      state.stage = "loading";
      state.stageMessage = message;
    }
    clearTransientUi();
  }

  function leaveBusy() {
    const restore = state.modeBeforeBusy || "navigate";
    state.modeBeforeBusy = null;
    state.mode = restore === "path" ? "navigate" : restore;
    if (state.stage === "loading") {
      state.stage = "idle";
      state.stageMessage = "";
    }
  }

  function setStage(stage: GraphSessionState["stage"], message = "") {
    state.stage = stage;
    state.stageMessage = message;
  }

  function setCounts(nodes: number, edges: number) {
    state.nodeCount = nodes;
    state.edgeCount = edges;
  }

  function setHover(
    payload: GraphSessionState["hover"],
  ) {
    if (state.mode === "path" || state.mode === "busy") {
      state.hover = null;
      return;
    }
    state.hover = payload;
  }

  function reset() {
    window.clearTimeout(statusTimer);
    Object.assign(state, createInitial());
  }

  return {
    state: readonly(state),
    /** mutable internal for island orchestration — prefer methods */
    raw: state,
    mode,
    selection,
    isBusy,
    isPath,
    setStatus,
    clearTransientUi,
    setSelection,
    clearSelection,
    enterNavigate,
    enterPath,
    togglePath,
    setPathA,
    setPathB,
    enterBusy,
    leaveBusy,
    setStage,
    setCounts,
    setHover,
    reset,
  };
}

export type GraphSession = ReturnType<typeof createGraphSession>;

export const GRAPH_SESSION_KEY = Symbol("mesh-kg-graph-session");
export const INSPECTOR_KEY = Symbol("mesh-kg-inspector");

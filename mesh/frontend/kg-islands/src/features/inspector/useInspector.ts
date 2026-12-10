import { computed, reactive, readonly } from "vue";
import { fetchEntity, fetchRelation, GraphApiError } from "@/features/graph/graphApi";
import type { EntityDetailDTO, GraphSummary, RelationDetailDTO } from "@/features/graph/types";
import type {
  ExploreHistoryEntry,
  InspectorOpenSource,
  InspectorTarget,
} from "./inspectorTypes";

const HISTORY_KEY = "mesh_kg_explore_history";

export function readHistory(): ExploreHistoryEntry[] {
  try {
    const raw = sessionStorage.getItem(HISTORY_KEY);
    const list = raw ? JSON.parse(raw) : [];
    return Array.isArray(list) ? list.slice(0, 8) : [];
  } catch {
    return [];
  }
}

export function pushHistory(entry: ExploreHistoryEntry) {
  const list = readHistory().filter((x) => x.id !== entry.id);
  list.unshift({
    id: entry.id,
    name: entry.name,
    kind: entry.kind || "",
    at: Date.now(),
  });
  try {
    sessionStorage.setItem(HISTORY_KEY, JSON.stringify(list.slice(0, 8)));
  } catch {
    /* ignore */
  }
}

function entityFromPartial(
  id: string,
  partial?: Partial<EntityDetailDTO> | null,
): EntityDetailDTO {
  return {
    id,
    name: partial?.name || id,
    kind: partial?.kind,
    kind_label: partial?.kind_label,
    color: partial?.color,
    size: partial?.size,
    degree: partial?.degree ?? partial?.relation_count,
    aliases: partial?.aliases || [],
    first_issue: partial?.first_issue,
    roles: partial?.roles,
    source: partial?.source,
    db_id: partial?.db_id,
    relations: partial?.relations,
    relation_count: partial?.relation_count,
  };
}

function relationFromPartial(
  id: string,
  partial?: Partial<RelationDetailDTO> | null,
): RelationDetailDTO {
  return {
    id,
    title: partial?.title,
    type: partial?.type,
    type_label: partial?.type_label,
    source_entity: partial?.source_entity,
    target_entity: partial?.target_entity,
    source_name: partial?.source_name,
    target_name: partial?.target_name,
    confidence: partial?.confidence,
    weak: partial?.weak,
    issue_slug: partial?.issue_slug,
    issue_label: partial?.issue_label,
    body: partial?.body,
    teams: partial?.teams,
    source: partial?.source,
    updated_at: partial?.updated_at,
  };
}

export function createInspectorController() {
  const state = reactive({
    target: { kind: "none" } as InspectorTarget,
    historyTick: 0,
  });

  const target = computed(() => state.target);
  const history = computed(() => {
    void state.historyTick;
    return readHistory();
  });

  function showOverview(summary: GraphSummary) {
    state.target = { kind: "overview", summary };
  }

  function showLoading(kind: "entity" | "relation", id: string, source?: InspectorOpenSource) {
    if (kind === "entity") {
      state.target = { kind: "entity", id, loading: true, source };
    } else {
      state.target = { kind: "relation", id, loading: true, source };
    }
  }

  function showError(kind: "entity" | "relation", id: string, error: string) {
    if (kind === "entity") {
      state.target = { kind: "entity", id, error, loading: false };
    } else {
      state.target = { kind: "relation", id, error, loading: false };
    }
  }

  async function openEntity(
    id: string,
    opts: {
      source?: InspectorOpenSource;
      seed?: Partial<EntityDetailDTO>;
      fetch?: boolean;
    } = {},
  ) {
    const source = opts.source || "graph-node";
    const seed = entityFromPartial(id, opts.seed);
    pushHistory({
      id,
      name: seed.name || id,
      kind: seed.kind_label || seed.kind,
      at: Date.now(),
    });
    state.historyTick += 1;

    if (opts.fetch === false) {
      state.target = { kind: "entity", id, data: seed, source, loading: false };
      return;
    }

    state.target = {
      kind: "entity",
      id,
      data: seed,
      loading: true,
      source,
    };

    try {
      const res = await fetchEntity(id);
      // Keep selection if user moved on
      const cur = state.target;
      if (cur.kind !== "entity" || cur.id !== id) return;
      if (res?.entity) {
        const merged = entityFromPartial(id, { ...seed, ...res.entity });
        state.target = { kind: "entity", id, data: merged, source, loading: false };
        pushHistory({
          id,
          name: merged.name || id,
          kind: merged.kind_label || merged.kind,
          at: Date.now(),
        });
        state.historyTick += 1;
      } else {
        state.target = {
          kind: "entity",
          id,
          data: seed,
          source,
          loading: false,
          error: "entity_not_found",
        };
      }
    } catch (err) {
      const cur = state.target;
      if (cur.kind !== "entity" || cur.id !== id) return;
      const msg =
        err instanceof GraphApiError ? err.message : err instanceof Error ? err.message : "fetch_failed";
      state.target = {
        kind: "entity",
        id,
        data: seed,
        source,
        loading: false,
        error: msg,
      };
    }
  }

  async function openRelation(
    id: string,
    opts: {
      source?: InspectorOpenSource;
      seed?: Partial<RelationDetailDTO>;
      fetch?: boolean;
    } = {},
  ) {
    const source = opts.source || "graph-edge";
    const seed = relationFromPartial(id, opts.seed);

    if (opts.fetch === false) {
      state.target = { kind: "relation", id, data: seed, source, loading: false };
      return;
    }

    state.target = { kind: "relation", id, data: seed, loading: true, source };

    try {
      const res = await fetchRelation(id);
      const cur = state.target;
      if (cur.kind !== "relation" || cur.id !== id) return;
      if (res?.relation) {
        const merged = relationFromPartial(id, { ...seed, ...res.relation });
        state.target = { kind: "relation", id, data: merged, source, loading: false };
      } else {
        state.target = {
          kind: "relation",
          id,
          data: seed,
          source,
          loading: false,
          error: "relation_not_found",
        };
      }
    } catch (err) {
      const cur = state.target;
      if (cur.kind !== "relation" || cur.id !== id) return;
      const msg =
        err instanceof GraphApiError ? err.message : err instanceof Error ? err.message : "fetch_failed";
      state.target = {
        kind: "relation",
        id,
        data: seed,
        source,
        loading: false,
        error: msg,
      };
    }
  }

  function close() {
    state.target = { kind: "none" };
  }

  return {
    target,
    history,
    showOverview,
    showLoading,
    showError,
    openEntity,
    openRelation,
    close,
    /** readonly snapshot for provide */
    state: readonly(state),
  };
}

export type InspectorController = ReturnType<typeof createInspectorController>;

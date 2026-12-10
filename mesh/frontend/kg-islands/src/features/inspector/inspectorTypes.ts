/**
 * Independent Inspector data contract — never pass Cytoscape node/edge objects.
 * Shared by Graph Island and (future) entity/relation list pages.
 */

import type {
  EntityDetailDTO,
  GraphSummary,
  RelationDetailDTO,
} from "@/features/graph/types";

export type InspectorOpenSource =
  | "graph-node"
  | "graph-edge"
  | "entity-list"
  | "relation-list"
  | "deep-link"
  | "history"
  | "overview"
  | "search";

export type InspectorTarget =
  | { kind: "none" }
  | { kind: "overview"; summary: GraphSummary }
  | {
      kind: "entity";
      id: string;
      data?: EntityDetailDTO;
      loading?: boolean;
      error?: string;
      source?: InspectorOpenSource;
    }
  | {
      kind: "relation";
      id: string;
      data?: RelationDetailDTO;
      loading?: boolean;
      error?: string;
      source?: InspectorOpenSource;
    }
  | {
      kind: "evidence";
      id: string;
      issue?: string;
      issueLabel?: string;
      body?: string;
      dataSource?: string;
      loading?: boolean;
      error?: string;
    };

/** Actions exposed to host pages (graph / list). Host decides how to navigate canvas. */
export interface InspectorActions {
  onExpandEntity?: (id: string) => void;
  onCollapseEntity?: (id: string) => void;
  onOpenRelation?: (id: string) => void;
  onOpenEntity?: (id: string) => void;
  onHighlightRelation?: (id: string) => void;
  onPathEnds?: (a: string, b: string) => void;
  onFocusHistory?: (id: string) => void;
}

export interface ExploreHistoryEntry {
  id: string;
  name: string;
  kind?: string;
  at: number;
}

export const EDIT_DISABLED_REASON = "写入 API 未开放";

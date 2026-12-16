/** Graph DTOs — mirror Mesh KG API; do not invent fields. */

export type DataProvenance = "live" | "derived" | "mock";

export interface GraphNodeDTO {
  id: string;
  name: string;
  kind?: string;
  kind_label?: string;
  color?: string;
  size?: number;
  degree?: number;
  aliases?: string[];
  first_issue?: string;
  roles?: string;
  source?: DataProvenance | string;
  db_id?: number | string;
  position?: { x: number; y: number };
}

export interface EvidenceItemDTO {
  item_id?: number | string;
  team?: string;
  snippet?: string;
  quote?: string;
  source_label?: string;
  channel?: string;
}

export interface GraphEdgeDTO {
  id: string;
  source: string;
  target: string;
  type?: string;
  type_label?: string;
  label?: string;
  title?: string;
  body?: string;
  confidence?: number;
  weak?: boolean;
  issue?: string;
  issue_label?: string;
  source_name?: string;
  target_name?: string;
  teams?: string[];
  evidence?: EvidenceItemDTO[];
  item_ids?: Array<number | string>;
  provenance_ok?: boolean | null;
  data_source?: DataProvenance | string;
}

export interface GraphMetaDTO {
  node_count?: number;
  edge_count?: number;
  live_nodes?: number;
  derived_nodes?: number;
  source?: string;
  data_note?: string;
  focus?: string | null;
  generated_at?: string;
}

export interface GraphPayload {
  nodes: GraphNodeDTO[];
  edges: GraphEdgeDTO[];
  meta?: GraphMetaDTO;
}

export interface EntityDetailDTO extends GraphNodeDTO {
  relations?: RelationDetailDTO[];
  relation_count?: number;
  db_kind?: string;
}

export interface RelationDetailDTO {
  id: string;
  title?: string;
  type?: string;
  type_label?: string;
  source_entity?: string;
  target_entity?: string;
  source_name?: string;
  target_name?: string;
  confidence?: number;
  weak?: boolean;
  issue?: string;
  issue_slug?: string;
  issue_label?: string;
  body?: string;
  teams?: string[];
  evidence?: EvidenceItemDTO[];
  item_ids?: Array<number | string>;
  provenance_ok?: boolean | null;
  source?: DataProvenance | string;
  updated_at?: string;
}

export interface NeighborsPayload {
  ok?: boolean;
  center: string;
  nodes: GraphNodeDTO[];
  edges: GraphEdgeDTO[];
  meta?: GraphMetaDTO;
}

export interface GraphSummary {
  nodeCount: number;
  edgeCount: number;
  liveNodes: number;
  derivedNodes: number;
  kindDist: { id: string; value: number; color: string }[];
  relDist: { id: string; value: number }[];
  dataNote: string;
  generatedAt: string;
}

export type GraphMode = "navigate" | "path" | "busy";

export type LayoutName = "cose" | "concentric" | "breadthfirst" | "circle";

export interface GraphBootstrap {
  graph: GraphPayload;
  kinds: string[];
  edgeTypes?: { id: string; label: string }[];
  kindColors?: Record<string, string>;
  focus?: string;
  kindsSelected?: string[];
  relTypesSelected?: string[];
}

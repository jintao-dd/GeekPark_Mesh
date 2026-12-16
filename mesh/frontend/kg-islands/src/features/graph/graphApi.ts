/** Fetch helpers for KG explorer (same-origin, session cookie). */

import type {
  EntityDetailDTO,
  GraphPayload,
  NeighborsPayload,
  RelationDetailDTO,
} from "./types";

export class GraphApiError extends Error {
  status: number;
  data: unknown;

  constructor(message: string, status: number, data: unknown) {
    super(message);
    this.name = "GraphApiError";
    this.status = status;
    this.data = data;
  }
}

async function getJson<T>(url: string): Promise<T> {
  const res = await fetch(url, {
    credentials: "same-origin",
    headers: { Accept: "application/json" },
  });
  let data: unknown = null;
  try {
    data = await res.json();
  } catch {
    data = null;
  }
  if (!res.ok) {
    const msg =
      data && typeof data === "object" && data !== null && "error" in data
        ? String((data as { error: unknown }).error)
        : `http_${res.status}`;
    throw new GraphApiError(msg, res.status, data);
  }
  return data as T;
}

export interface FetchGraphParams {
  focus?: string;
  kinds?: string;
  relTypes?: string;
  maxNodes?: number;
}

export function fetchGraph(params: FetchGraphParams = {}): Promise<GraphPayload> {
  const q = new URLSearchParams();
  if (params.focus) q.set("focus", params.focus);
  if (params.kinds) q.set("kinds", params.kinds);
  if (params.relTypes) q.set("rel_types", params.relTypes);
  if (params.maxNodes) q.set("max_nodes", String(params.maxNodes));
  const qs = q.toString();
  return getJson(`/admin/kg/api/graph${qs ? `?${qs}` : ""}`);
}

export function fetchEntity(id: string): Promise<{ ok?: boolean; entity?: EntityDetailDTO }> {
  return getJson(`/admin/kg/api/entity?id=${encodeURIComponent(id)}`);
}

export function fetchRelation(
  id: string,
): Promise<{ ok?: boolean; relation?: RelationDetailDTO }> {
  return getJson(`/admin/kg/api/relation?id=${encodeURIComponent(id)}`);
}

export function fetchNeighbors(id: string, limit = 48): Promise<NeighborsPayload> {
  return getJson(
    `/admin/kg/api/neighbors?id=${encodeURIComponent(id)}&limit=${encodeURIComponent(limit)}`,
  );
}

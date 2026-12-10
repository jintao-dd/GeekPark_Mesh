/** Fetch helpers for KG explorer (same-origin, session cookie). */

async function getJson(url) {
  const res = await fetch(url, {
    credentials: "same-origin",
    headers: { Accept: "application/json" },
  });
  let data = null;
  try {
    data = await res.json();
  } catch (_) {
    data = null;
  }
  if (!res.ok) {
    const err = new Error((data && data.error) || `http_${res.status}`);
    err.status = res.status;
    err.data = data;
    throw err;
  }
  return data;
}

export function fetchGraph(params = {}) {
  const q = new URLSearchParams();
  if (params.focus) q.set("focus", params.focus);
  if (params.kinds) q.set("kinds", params.kinds);
  if (params.relTypes) q.set("rel_types", params.relTypes);
  if (params.maxNodes) q.set("max_nodes", String(params.maxNodes));
  const qs = q.toString();
  return getJson(`/admin/kg/api/graph${qs ? `?${qs}` : ""}`);
}

export function fetchEntity(id) {
  return getJson(`/admin/kg/api/entity?id=${encodeURIComponent(id)}`);
}

export function fetchRelation(id) {
  return getJson(`/admin/kg/api/relation?id=${encodeURIComponent(id)}`);
}

export function fetchNeighbors(id, limit = 48) {
  return getJson(
    `/admin/kg/api/neighbors?id=${encodeURIComponent(id)}&limit=${encodeURIComponent(limit)}`
  );
}

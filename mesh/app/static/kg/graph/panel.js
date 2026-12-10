/** Knowledge detail panel: overview / entity / relation. */

import { escapeHtml, formatPct } from "./util.js";

const HISTORY_KEY = "mesh_kg_explore_history";

export function readHistory() {
  try {
    const raw = sessionStorage.getItem(HISTORY_KEY);
    const list = raw ? JSON.parse(raw) : [];
    return Array.isArray(list) ? list.slice(0, 8) : [];
  } catch (_) {
    return [];
  }
}

export function pushHistory(entry) {
  const list = readHistory().filter((x) => x.id !== entry.id);
  list.unshift({
    id: entry.id,
    name: entry.name,
    kind: entry.kind || "",
    at: Date.now(),
  });
  try {
    sessionStorage.setItem(HISTORY_KEY, JSON.stringify(list.slice(0, 8)));
  } catch (_) {}
}

function barRow(label, value, max, color) {
  const pct = max ? Math.max(4, Math.round((value / max) * 100)) : 0;
  return `<div class="kg-dist-row">
    <div class="kg-dist-meta"><span>${escapeHtml(label)}</span><b>${value}</b></div>
    <div class="kg-dist-track"><i style="width:${pct}%;background:${escapeHtml(color || "#5D9277")}"></i></div>
  </div>`;
}

export function createPanel(root) {
  if (!root) {
    return {
      showIdle() {},
      showOverview() {},
      showLoading() {},
      showError() {},
      showNode() {},
      showEdge() {},
    };
  }

  function setHtml(html) {
    root.innerHTML = html;
  }

  function showLoading(label) {
    setHtml(
      `<div class="kg-panel-state"><span class="kg-spinner" aria-hidden="true"></span><p>${escapeHtml(
        label || "加载中…"
      )}</p></div>`
    );
  }

  function showError(msg) {
    setHtml(`<div class="kg-panel-state is-err"><p>${escapeHtml(msg || "加载失败")}</p></div>`);
  }

  function showOverview(summary, opts = {}) {
    const s = summary || {};
    const kindMax = Math.max(1, ...(s.kindDist || []).map((x) => x.value));
    const relMax = Math.max(1, ...(s.relDist || []).map((x) => x.value));
    const history = readHistory();
    const histHtml = history.length
      ? `<ul class="kg-hist">${history
          .map(
            (h) =>
              `<li><button type="button" data-kg-hist="${escapeHtml(h.id)}">${escapeHtml(
                h.name
              )}</button><span>${escapeHtml(h.kind || "")}</span></li>`
          )
          .join("")}</ul>`
      : `<p class="kg-muted kg-sm">选择节点后会记录在此，便于回看。</p>`;

    setHtml(
      `<div class="kg-detail-head">
        <div class="k">图谱概览</div>
        <h3>当前探索视图</h3>
        <p class="kg-lead">企业知识关系子图 · 边来自已上线周报派生</p>
      </div>
      <div class="kg-stat-strip">
        <div><b>${s.nodeCount || 0}</b><span>节点</span></div>
        <div><b>${s.edgeCount || 0}</b><span>关系</span></div>
        <div><b>${s.liveNodes || 0}</b><span>live</span></div>
        <div><b>${s.derivedNodes || 0}</b><span>derived</span></div>
      </div>
      <div class="k">实体类型分布</div>
      <div class="kg-dist">
        ${(s.kindDist || []).slice(0, 6).map((x) => barRow(x.id, x.value, kindMax, x.color)).join("") ||
          '<p class="kg-muted kg-sm">暂无</p>'}
      </div>
      <div class="k">关系类型分布</div>
      <div class="kg-dist">
        ${(s.relDist || []).slice(0, 6).map((x) => barRow(x.id, x.value, relMax, "#7BA88A")).join("") ||
          '<p class="kg-muted kg-sm">暂无</p>'}
      </div>
      <div class="k">最近探索</div>
      ${histHtml}
      <p class="kg-footnote">点击画布空白可回到概览。数据标注 live / derived，不含 mock 伪装。</p>`
    );

    root.querySelectorAll("[data-kg-hist]").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (opts.onFocus) opts.onFocus(btn.getAttribute("data-kg-hist"));
      });
    });
  }

  function showIdle(msg) {
    setHtml(`<p class="kg-muted">${escapeHtml(msg || "")}</p>`);
  }

  function showNode(meta, opts = {}) {
    const d = meta || {};
    const id = d.id || "";
    const aliases = (d.aliases || []).filter(Boolean);
    const rels = (d.relations || []).slice(0, 6);
    pushHistory({ id, name: d.name || id, kind: d.kind_label || d.kind });

    const relList = rels.length
      ? `<ul class="kg-rel-mini">${rels
          .map((r) => {
            const other =
              r.source_entity === id ? r.target_name : r.source_name;
            return `<li>
              <button type="button" data-kg-rel="${escapeHtml(r.id)}">${escapeHtml(
              r.type_label || r.type || "关系"
            )}</button>
              <span>${escapeHtml(other || "")}</span>
            </li>`;
          })
          .join("")}</ul>`
      : `<p class="kg-muted kg-sm">当前视图未见更多关联；可尝试「展开关联」。</p>`;

    setHtml(
      `<div class="kg-detail-head">
        <div class="k">实体</div>
        <h3>${escapeHtml(d.name || id || "—")}</h3>
        <div class="kg-detail-tags">
          <span class="kg-badge ok">${escapeHtml(d.kind_label || d.kind || "未分类")}</span>
          <span class="kg-source-tag">${escapeHtml(d.source || "—")}</span>
        </div>
        <p class="kg-lead">${escapeHtml(
          d.roles || (d.source === "derived" ? "由周报关系端点派生，库中可能无独立实体行。" : "知识资产实体")
        )}</p>
      </div>
      <div class="kg-kv">
        <div><span>关联度</span><b>${escapeHtml(String(d.degree ?? d.relation_count ?? "—"))}</b></div>
        <div><span>首次出现</span><b class="kg-mono">${escapeHtml(d.first_issue || "—")}</b></div>
      </div>
      <div class="k">别名</div>
      <p>${aliases.length ? escapeHtml(aliases.join("、")) : "—"}</p>
      <div class="k">关联关系</div>
      ${relList}
      <div class="kg-detail-actions">
        ${opts.onExpand ? `<button type="button" class="kg-btn pri" data-kg-act="expand">展开关联</button>` : ""}
        ${opts.onCollapse ? `<button type="button" class="kg-btn" data-kg-act="collapse">折叠展开</button>` : ""}
        <a class="kg-btn" href="/admin/kg/entities/${encodeURIComponent(id)}">完整详情</a>
        <a class="kg-btn" href="/admin/kg/graph?focus=${encodeURIComponent(id)}">设为中心</a>
      </div>`
    );

    const expandBtn = root.querySelector('[data-kg-act="expand"]');
    if (expandBtn && opts.onExpand) expandBtn.addEventListener("click", () => opts.onExpand(d));
    const collapseBtn = root.querySelector('[data-kg-act="collapse"]');
    if (collapseBtn && opts.onCollapse) collapseBtn.addEventListener("click", () => opts.onCollapse(d));
    root.querySelectorAll("[data-kg-rel]").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (opts.onOpenRelation) opts.onOpenRelation(btn.getAttribute("data-kg-rel"));
      });
    });
  }

  function showEdge(meta, opts = {}) {
    const d = meta || {};
    const conf = formatPct(d.confidence);
    const weak = d.weak
      ? `<span class="kg-badge warn">弱关系</span>`
      : `<span class="kg-badge ok">常规</span>`;

    setHtml(
      `<div class="kg-detail-head">
        <div class="k">关系</div>
        <h3>${escapeHtml(d.title || d.label || d.type_label || "关系")}</h3>
        <div class="kg-detail-tags">
          <span class="kg-badge muted">${escapeHtml(d.type_label || d.type || "—")}</span>
          ${weak}
          <span class="kg-source-tag">${escapeHtml(d.data_source || "derived")}</span>
        </div>
      </div>
      <div class="kg-path-card">
        <button type="button" data-kg-act="focus-src">${escapeHtml(d.source_name || d.source || "—")}</button>
        <span class="kg-path-arrow" aria-hidden="true">→</span>
        <button type="button" data-kg-act="focus-tgt">${escapeHtml(d.target_name || d.target || "—")}</button>
      </div>
      <div class="kg-kv">
        <div><span>置信度</span><b class="kg-mono">${escapeHtml(conf)}</b></div>
        <div><span>方向</span><b>有向</b></div>
      </div>
      <div class="k">来源期次</div>
      <p class="kg-mono">${
        d.issue
          ? `<a href="/admin/issue/${encodeURIComponent(d.issue)}">${escapeHtml(
              d.issue_label || d.issue
            )}</a>`
          : "—"
      }</p>
      <div class="k">来源证据</div>
      <p class="kg-evidence">${escapeHtml(d.body || "无正文摘要（derived from published_json.relations）")}</p>
      <div class="kg-detail-actions">
        <button type="button" class="kg-btn pri" data-kg-act="highlight-path">高亮路径</button>
        ${
          d.source && d.target
            ? `<button type="button" class="kg-btn" data-kg-act="path-ends">路径探索两端</button>`
            : ""
        }
      </div>`
    );

    const src = root.querySelector('[data-kg-act="focus-src"]');
    const tgt = root.querySelector('[data-kg-act="focus-tgt"]');
    const hi = root.querySelector('[data-kg-act="highlight-path"]');
    const pe = root.querySelector('[data-kg-act="path-ends"]');
    if (src && opts.onFocusNode) {
      src.addEventListener("click", () => opts.onFocusNode(d.source));
    }
    if (tgt && opts.onFocusNode) {
      tgt.addEventListener("click", () => opts.onFocusNode(d.target));
    }
    if (hi && opts.onHighlightEdge) hi.addEventListener("click", () => opts.onHighlightEdge(d.id));
    if (pe && opts.onPathEnds) pe.addEventListener("click", () => opts.onPathEnds(d.source, d.target));
  }

  return { showIdle, showOverview, showLoading, showError, showNode, showEdge, setHtml };
}

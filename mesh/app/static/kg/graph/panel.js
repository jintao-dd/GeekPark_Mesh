/** Detail panel rendering for nodes / edges. */

import { escapeHtml, formatPct } from "./util.js";

export function createPanel(root) {
  if (!root) {
    return {
      showIdle() {},
      showLoading() {},
      showError() {},
      showNode() {},
      showEdge() {},
    };
  }

  function setHtml(html) {
    root.innerHTML = html;
  }

  function showIdle(msg) {
    setHtml(
      `<p class="kg-muted">${escapeHtml(
        msg || "点击节点或关系查看详情。拖拽平移，滚轮缩放。"
      )}</p>`
    );
  }

  function showLoading(label) {
    setHtml(
      `<div class="kg-panel-state"><span class="kg-spinner" aria-hidden="true"></span><p>${escapeHtml(
        label || "加载中…"
      )}</p></div>`
    );
  }

  function showError(msg) {
    setHtml(
      `<div class="kg-panel-state is-err"><p>${escapeHtml(msg || "加载失败")}</p></div>`
    );
  }

  function showNode(meta, opts = {}) {
    const d = meta || {};
    const id = d.id || "";
    const source = d.source || "—";
    const aliases = (d.aliases || []).filter(Boolean);
    const actions = [];
    if (opts.onExpand) {
      actions.push(
        `<button type="button" class="kg-btn" data-kg-act="expand">展开关联</button>`
      );
    }
    actions.push(
      `<a class="kg-btn" href="/admin/kg/entities/${encodeURIComponent(id)}">实体页</a>`
    );
    if (id) {
      actions.push(
        `<a class="kg-btn pri" href="/admin/kg/graph?focus=${encodeURIComponent(id)}">以它为中心</a>`
      );
    }

    setHtml(
      `<div class="kg-detail-head">
        <div class="k">实体</div>
        <h3>${escapeHtml(d.name || id || "—")}</h3>
        <div class="kg-detail-tags">
          <span class="kg-badge ok">${escapeHtml(d.kind_label || d.kind || "未分类")}</span>
          <span class="kg-source-tag">${escapeHtml(source)}</span>
        </div>
      </div>
      <div class="k">关联度</div><p>${escapeHtml(String(d.degree ?? "—"))}</p>
      <div class="k">别名</div><p>${aliases.length ? escapeHtml(aliases.join("、")) : "—"}</p>
      <div class="k">首次出现</div><p class="kg-mono">${escapeHtml(d.first_issue || "—")}</p>
      <div class="k">角色备注</div><p>${escapeHtml(d.roles || "—")}</p>
      <div class="kg-detail-actions">${actions.join("")}</div>`
    );

    const expandBtn = root.querySelector('[data-kg-act="expand"]');
    if (expandBtn && typeof opts.onExpand === "function") {
      expandBtn.addEventListener("click", () => opts.onExpand(d));
    }
  }

  function showEdge(meta, opts = {}) {
    const d = meta || {};
    const conf = formatPct(d.confidence);
    const weak = d.weak ? `<span class="kg-badge warn">弱关系</span>` : `<span class="kg-badge ok">常规</span>`;
    setHtml(
      `<div class="kg-detail-head">
        <div class="k">关系</div>
        <h3>${escapeHtml(d.title || d.label || d.type_label || "关系")}</h3>
        <div class="kg-detail-tags">
          <span class="kg-badge muted">${escapeHtml(d.type_label || d.type || "—")}</span>
          ${weak}
          <span class="kg-source-tag">${escapeHtml(d.data_source || d.provenance || "derived")}</span>
        </div>
      </div>
      <div class="k">起点</div>
      <p><a href="#" data-kg-act="focus-src">${escapeHtml(d.source_name || d.source || "—")}</a></p>
      <div class="k">终点</div>
      <p><a href="#" data-kg-act="focus-tgt">${escapeHtml(d.target_name || d.target || "—")}</a></p>
      <div class="k">置信度</div><p class="kg-mono">${escapeHtml(conf)}</p>
      <div class="k">来源期次</div>
      <p class="kg-mono">${
        d.issue
          ? `<a href="/admin/issue/${encodeURIComponent(d.issue)}">${escapeHtml(
              d.issue_label || d.issue
            )}</a>`
          : "—"
      }</p>
      <div class="k">证据摘要</div>
      <p class="kg-evidence">${escapeHtml(d.body || "无正文摘要（derived from published_json）")}</p>
      <div class="kg-detail-actions">
        <button type="button" class="kg-btn" data-kg-act="highlight-path">高亮该边</button>
      </div>`
    );

    const src = root.querySelector('[data-kg-act="focus-src"]');
    const tgt = root.querySelector('[data-kg-act="focus-tgt"]');
    const hi = root.querySelector('[data-kg-act="highlight-path"]');
    if (src && opts.onFocusNode) {
      src.addEventListener("click", (e) => {
        e.preventDefault();
        opts.onFocusNode(d.source);
      });
    }
    if (tgt && opts.onFocusNode) {
      tgt.addEventListener("click", (e) => {
        e.preventDefault();
        opts.onFocusNode(d.target);
      });
    }
    if (hi && opts.onHighlightEdge) {
      hi.addEventListener("click", () => opts.onHighlightEdge(d.id));
    }
  }

  return { showIdle, showLoading, showError, showNode, showEdge, setHtml };
}

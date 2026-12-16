/* GeekPark Mesh · 周报后台主控台
 *
 * 与设计稿 v0.8 的差别只有一处，且是刻意的：
 * 管线进度不是本地计时器，而是轮询后端真实执行状态。
 * 后端做到哪一步，界面才走到哪一步——UI 上出现的每一条，后端必须真的做。
 */
const $ = s => document.querySelector(s);
const $$ = s => [...document.querySelectorAll(s)];
const A = window.MESHADMIN;

const STEPS = [['放入素材', 0], ['挖掘 & 脱敏', 0], ['审校', 0], ['确认上线', 1]];
const SCREEN = [1, 3, 4, 5];
const S = { step: A.startStep || 0, running: false, autoPreviewAfterMining: false };
const AUTO_PREVIEW_KEY = 'meshAutoPreview:' + (A.slug || '');
function setAutoPreview(on) {
  S.autoPreviewAfterMining = !!on;
  try {
    if (on) sessionStorage.setItem(AUTO_PREVIEW_KEY, '1');
    else sessionStorage.removeItem(AUTO_PREVIEW_KEY);
  } catch (_) {}
}

const JSON_HDR = { Accept: 'application/json' };

function submitPreparePreview() {
  startPreparePreview();
}

async function startPreparePreview(opts) {
  const force = !!(opts && opts.force);
  const t2 = $('#to2');
  if (t2) t2.disabled = true;
  S.enteredPreview = false;
  showBusy('正在准备预览…', '闸门通过后即可进页，后台继续出卡与草稿');
  try {
    const r = await fetch(`/admin/issue/${A.slug}/preview/start?force=${force ? 1 : 0}`, {
      method: 'POST',
      headers: JSON_HDR,
    });
    const st = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(st.error || st.detail || ('HTTP ' + r.status));
    if (st.error && !st.running) throw new Error(st.error);
  } catch (e) {
    hideBusy();
    if (t2) t2.disabled = false;
    toast('无法启动生成：' + (e.message || e));
    return;
  }
  pollPreview();
}

async function pollPreview() {
  try {
    const r = await fetch(`/admin/issue/${A.slug}/preview/status`, { headers: JSON_HDR });
    const st = await r.json();
    if (st.error && !st.running) {
      hideBusy();
      toast(st.error);
      const t2 = $('#to2'); if (t2) t2.disabled = false;
      // 已开门仍可进页看部分结果
      if (st.preview_ready && st.preview_url && !S.enteredPreview) {
        S.enteredPreview = true;
        location.href = st.preview_url;
      }
      return;
    }
    // 渐进：骨架就绪即可进预览，任务继续在后台跑
    if (st.preview_ready && st.preview_url && !S.enteredPreview && (st.running || st.done)) {
      S.enteredPreview = true;
      showBusy(st.message || '已可进入预览…', '后台继续生成，进页后可看进度');
      location.href = st.preview_url;
      return;
    }
    if (st.done && st.preview_url) {
      const bits = [];
      const dropped = st.dropped_relations || [];
      const res = st.resilience || {};
      const skipped = res.skipped || [];
      if (dropped.length) bits.push('已隐藏关系卡 ' + dropped.length + ' 张');
      if (skipped.length) bits.push('跳过 ' + skipped.length + ' 项');
      if (res.retry_total) bits.push('自动重试 ' + res.retry_total + ' 次');
      if (bits.length) {
        try {
          sessionStorage.setItem('meshPreviewDegrade:' + A.slug, JSON.stringify({
            message: st.message || '',
            dropped: dropped,
            skipped: skipped,
            retry_total: res.retry_total || 0,
            final_status: st.final_status || 'ok',
          }));
        } catch (_) {}
        toast(bits.join('；'), 5000);
      }
      if (!S.enteredPreview) {
        showBusy(st.message || '完成，正在进入预览…', bits.length ? bits.join('；') : '请稍候');
        location.href = st.preview_url;
      }
      return;
    }
    const hint = (st.cards_total > 0)
      ? `要点卡 ${st.cards_done || 0}/${st.cards_total}` + (st.message ? ' · ' + st.message : '')
      : ((st.total > 0 && st.cur > 0) ? `进度 ${st.cur}/${st.total}` : '闸门通过后即可进页');
    showBusy(st.message || '正在生成要点卡与草稿…', hint);
    if (st.running) setTimeout(pollPreview, 900);
    else {
      hideBusy();
      const t2 = $('#to2'); if (t2) t2.disabled = false;
    }
  } catch (e) {
    hideBusy();
    toast('生成状态查询失败，请刷新后重试');
    const t2 = $('#to2'); if (t2) t2.disabled = false;
  }
}

function canEnter(n) {
  if (n <= 0) return true;
  if (n === 1) return document.querySelectorAll('#frows .frow').length > 0;
  if (n === 2) return !!A.hasItems;
  if (n === 3) {
    return !!A.hasItems
      && A.cardCount > 0
      && A.hasDraft
      && !A.draftStale
      && A.nNoOwner === 0;
  }
  return false;
}
function guardStep(n) {
  if (canEnter(n)) return true;
  if (n === 1) toast('请先放入素材');
  else if (n === 2) toast('请先完成挖掘与脱敏');
  else if (n === 3) {
    if (A.draftStale || !A.hasDraft) toast('请先生成周报草稿');
    else if (A.nNoOwner > 0) toast('还有条目待指定归属');
    else toast('请先完成审校并生成草稿');
  }
  return false;
}
function renderDots() {
  // 顶栏四步已去掉；主路径是「生成预览 → 预览编辑」
  const el = $('#dots');
  if (el) el.innerHTML = '';
}
function syncState() {
  const el = $('#state');
  if (!el) return;
  if (A.issueStatus === 'published') {
    el.innerHTML = `${A.periodLabel} · <b>已上线</b>`;
    return;
  }
  const labels = ['收集素材', '挖掘中', '可预览编辑', '可重新上线'];
  el.textContent = labels[S.step] || '收集素材';
}

function toast(t, ms) {
  const e = $('#toast'); e.textContent = t; e.classList.add('on');
  clearTimeout(e._t); e._t = setTimeout(() => e.classList.remove('on'), ms || 2600);
}
function renderReviewSummary() {
  const verdict = $('#verdict');
  if (verdict) {
    const hold = A.nNoOwner > 0 || !A.hasDraft || A.draftStale;
    verdict.className = 'verdict' + (hold ? ' hold' : '');
    verdict.innerHTML = `<div class="big"><svg viewBox="0 0 24 24">${hold ? '<path d="M12 8v5"/><path d="M12 16h.01"/><path d="M10.29 3.86l-7.5 13A1 1 0 0 0 3.66 18h16.68a1 1 0 0 0 .87-1.5l-7.5-13a1 1 0 0 0-1.74 0z"/>' : '<path d="M20 6L9 17l-5-5"/>'}</svg></div><div class="tx"><h2>${hold ? '还有项目需要人工确认' : '核对状态基本就绪'}</h2><p>${hold ? `当前还有 <b>${A.nNoOwner}</b> 条待判定归属，${A.hasDraft && !A.draftStale ? '草稿已生成' : '草稿尚未生成或已过期'}。` : `已生成 <b>${A.cardCount}</b> 张团队卡，条目 <b>${A.nItems}</b> 条，已合并 <b>${A.nMerged}</b> 组，草稿可进入上线前检查。`}</p></div>`;
  }
  const attn = $('#attn');
  if (attn) {
    const items = [];
    if (A.nNoOwner > 0) items.push(`还有 ${A.nNoOwner} 条条目待指定归属`);
    if (!A.hasDraft || A.draftStale) items.push(A.draftStale ? '挖掘或卡片已变更，请重新生成周报草稿' : '周报草稿尚未生成');
    if (A.nBlocked > 0) items.push(`有 ${A.nBlocked} 条 ⑤区 / L3 内容被硬拦`);
    attn.className = 'attn' + (items.length ? '' : ' empty-attn');
    attn.innerHTML = items.length
      ? `<h4><span class="dotr"></span>这一步建议你先看这些</h4><p class="sub">这里只列当前最需要人工处理的事项。</p>${items.map(x => `<div class="acard"><div class="q">${x}</div></div>`).join('')}`
      : '';
  }
  const to4 = $('#to4');
  if (to4) to4.disabled = !canEnter(3);
  syncPublishGate();
}
function syncPublishGate() {
  const pub = $('#publish');
  if (!pub) return;
  const ready = canEnter(3);
  pub.disabled = !ready;
  pub.title = ready ? '' : '上线前检查未全部通过';
}
function show(id, opts = {}) {
  $$('.screen').forEach(x => x.classList.remove('on'));
  const el = $('#' + id);
  if (el) {
    // 重新触发进入动画，避免像硬切页
    void el.offsetWidth;
    el.classList.add('on');
  }
  if (opts.scroll) window.scrollTo({ top: 0, behavior: 'smooth' });
}
function go(n, opts = {}) {
  S.step = n;
  show('s' + SCREEN[n], opts);
  renderDots();
  syncState();
  renderReviewSummary();
}
function restoreScroll() {
  const y = sessionStorage.getItem('meshRestoreScroll');
  if (y == null) return;
  sessionStorage.removeItem('meshRestoreScroll');
  requestAnimationFrame(() => window.scrollTo(0, +y));
}
$$('[data-go]').forEach(b => b.onclick = () => {
  const n = +b.dataset.go;
  if (n < S.step || guardStep(n)) go(n, { scroll: true });
});
$$('form.ops').forEach(form => {
  form.addEventListener('submit', () => {
    sessionStorage.setItem('meshRestoreScroll', String(window.scrollY));
  });
});
addEventListener('scroll', () => $('#chrome').classList.toggle('solid', scrollY > 10));

/* ---------- 第一步：拖入即上传（AJAX，不整页刷新） ---------- */
const drop = $('#drop'), fi = $('#fi'), upform = $('#upform');
const DROP_IDLE = '拖到这里，或点击选择';

function escHtml(t) {
  return String(t || '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

function teamOptions(selected) {
  return (A.sourcePicks || A.teams || []).map(t =>
    `<option value="${escHtml(t)}"${t === selected ? ' selected' : ''}>${escHtml(t)}</option>`
  ).join('');
}

function splitHint(meta) {
  if (!meta) return '';
  let m = meta;
  if (typeof meta === 'string') {
    try { m = JSON.parse(meta); } catch (_) { return ''; }
  }
  const sp = (m && m.split) || {};
  const n = sp.segments || 0;
  const mode = sp.mode || '';
  if (mode === 'multi' && n > 1) {
    const types = sp.types || {};
    const brief = Object.keys(types).sort().map(k => `${k}×${types[k]}`).join('、');
    return brief ? ` · 已拆 ${n} 段（${brief}）` : ` · 已拆 ${n} 段`;
  }
  if (mode === 'single') return ' · 整包 1 段';
  if (mode === 'fallback') return ' · 降级整段抽取';
  if (n === 1) return ' · 整包 1 段';
  if (n > 1) return ` · 已拆 ${n} 段`;
  return '';
}

function sourceRowHtml(s) {
  const viewLabel = A.canRawView ? '查看原文' : '查看条目';
  const viewLink = A.canWrite
    ? `<a class="src-link" href="/admin/source/${+s.id}">${viewLabel}</a>`
    : '';
  const del = A.canWrite
    ? `<form method="post" action="/admin/source/${+s.id}/delete" class="js-confirm js-ajax" data-title="移除来源" data-body="删除该来源及其条目？" data-ok="移除"><button class="x" type="submit">移除</button></form>`
    : '';
  return `<div class="frow is-new" data-source-id="${+s.id}">
    <div class="nm">
      <b>${escHtml(s.title || '')}</b>
      <div class="meta-edits">
        <label class="meta-lbl">团队</label>
        <select class="meta-sel" data-field="team" title="选择提交团队或编辑部材料类型">${teamOptions(s.team)}</select>
      </div>
    </div>
    <div class="dept"><div class="hint">${+(s.n || 0)} 字 · ${s.extracted ? '已抽取' : '未抽取'}${splitHint(s.meta)}</div></div>
    <div class="frow-acts">${viewLink}${del}</div>
  </div>`;
}

function bindMetaSels(root) {
  if (!A.canWrite) return;
  (root || document).querySelectorAll('#frows .meta-sel[data-field="team"]').forEach(sel => {
    if (sel.dataset.bound) return;
    sel.dataset.bound = '1';
    sel.addEventListener('change', async () => {
      const row = sel.closest('[data-source-id]');
      if (!row) return;
      const id = +row.dataset.sourceId;
      const team = sel.value;
      const payload = { id, team };
      sel.disabled = true;
      try {
        const r = await fetch('/api/source_meta', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
          body: JSON.stringify(payload),
        });
        const j = await r.json().catch(() => ({}));
        if (!r.ok) {
          throw new Error(j.detail || j.error || ('HTTP ' + r.status));
        }
        toast(j.need_reextract ? '已保存；该混合来源需重新抽取' : '已保存');
      } catch (e) {
        toast('保存失败：' + (e.message || e));
      } finally {
        sel.disabled = false;
      }
    });
  });
}

function refreshSourceCount() {
  const n = document.querySelectorAll('#frows .frow').length;
  const fc = $('#fcount'); if (fc) fc.textContent = String(n);
  const to2 = $('#to2'); if (to2) to2.disabled = n === 0;
  const clearForm = document.querySelector('form.js-clear-sources');
  if (clearForm) {
    clearForm.style.display = n === 0 ? 'none' : '';
    const btn = clearForm.querySelector('button[type="submit"]');
    if (btn) btn.disabled = false;
  }
  const fm = $('#fmeta');
  if (fm && n === 0) fm.textContent = '条目 0 · 其中硬拦 0';
  syncSourcesGate(n);
}

function syncSourcesGate(n) {
  const chk = $('#chk');
  if (!chk) return;
  const items = [...chk.querySelectorAll('li')];
  if (!items.length) return;
  // 已放入材料
  items[0].className = n > 0 ? 'ok' : 'bad';
  const s0 = items[0].querySelector('small');
  if (s0) s0.textContent = `${n} 个来源`;
  // 已完成挖掘：清空来源时条目一并删掉
  if (items[1] && n === 0) {
    items[1].className = 'bad';
    const s1 = items[1].querySelector('small');
    if (s1) s1.textContent = '条目 0 · 硬拦 0';
  }
  // 草稿过期提示
  if (items[3] && A.draftStale) {
    items[3].className = 'bad';
    const s3 = items[3].querySelector('small');
    if (s3) s3.textContent = '挖掘/卡片已变更，请重新生成';
  }
  // 拆段确认
  const reviewLi = items.find(x => (x.textContent || '').includes('内容聚合拆段'));
  if (reviewLi && n === 0) {
    reviewLi.className = 'ok';
    const sm = reviewLi.querySelector('small');
    if (sm) sm.textContent = '无待确认（仅聚合包需要）';
  }
}

function clearSourceRowsUi(opts) {
  const deleted = (opts && opts.deleted) || 0;
  const box = $('#frows');
  if (!box) return;
  box.querySelectorAll('.frow').forEach(el => el.remove());
  if (!box.querySelector('.note')) {
    box.insertAdjacentHTML('beforeend', '<div class="note">还没有放入任何材料。</div>');
  }
  resetUploadQueuePanel();
  // 后端已删条目；同步前端状态，避免仍以为可挖掘/可上线
  A.hasItems = false;
  A.nItems = 0;
  A.nBlocked = 0;
  A.nNoOwner = 0;
  A.sourcesDirty = false;
  if (A.hasDraft) A.draftStale = true;
  refreshSourceCount();
  renderReviewSummary();
  // 挖掘/拆段待确认列表（若有）
  document.querySelectorAll('#weakBox').forEach(() => {});
  const hintReview = [...document.querySelectorAll('.hint')].find(el => (el.textContent || '').includes('待确认拆段'));
  if (hintReview) hintReview.remove();
}

function prependSources(list) {
  const box = $('#frows');
  if (!box || !list || !list.length) return;
  const empty = box.querySelector('.note');
  if (empty) empty.remove();
  // 本批按上传顺序返回；列表按 id 倒序展示，新文件在上
  box.insertAdjacentHTML('afterbegin', [...list].reverse().map(sourceRowHtml).join(''));
  bindMetaSels(box);
  bindMeshConfirms(box);
  refreshSourceCount();
  requestAnimationFrame(() => {
    box.querySelectorAll('.frow.is-new').forEach(el => {
      el.addEventListener('animationend', () => el.classList.remove('is-new'), { once: true });
    });
  });
}

let _jszipLoading = null;
function loadJSZip() {
  if (window.JSZip) return Promise.resolve(window.JSZip);
  if (_jszipLoading) return _jszipLoading;
  _jszipLoading = new Promise((resolve, reject) => {
    const s = document.createElement('script');
    s.src = '/static/vendor/jszip.min.js?v=3.10.1';
    s.async = true;
    s.onload = () => (window.JSZip ? resolve(window.JSZip) : reject(new Error('JSZip missing')));
    s.onerror = () => reject(new Error('JSZip load failed'));
    document.head.appendChild(s);
  });
  return _jszipLoading;
}

/** 上传前去掉 docx 内嵌图/嵌入物，避免大文件卡死（nginx 499）。 */
async function stripDocxMediaClient(file) {
  const name = file && file.name ? String(file.name) : '';
  if (!/\.docx$/i.test(name)) return file;
  // 小于 1.5MB 通常无大图，原样传
  if ((file.size || 0) < 1.5 * 1024 * 1024) return file;
  const JSZip = await loadJSZip();
  const zip = await JSZip.loadAsync(await file.arrayBuffer());
  let removed = 0;
  Object.keys(zip.files).forEach((path) => {
    const p = path.replace(/\\/g, '/');
    if (p.startsWith('word/media/') || p.startsWith('word/embeddings/')) {
      zip.remove(path);
      removed += 1;
    }
  });
  if (!removed) return file;
  const blob = await zip.generateAsync({
    type: 'blob',
    compression: 'DEFLATE',
    compressionOptions: { level: 6 },
  });
  return new File([blob], name, {
    type: file.type || 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    lastModified: file.lastModified || Date.now(),
  });
}

const UPLOAD_MAX_BYTES = 80 * 1024 * 1024;
const UPLOAD_TIMEOUT_MS = 180000;

const uqBox = $('#uploadQueue');
const uqList = $('#uqList');
const uqSum = $('#uqSum');
const uqCancelBtn = $('#uqCancel');
const rejBox = $('#rej');

/** @type {{id:string,file:File,name:string,status:string,msg:string,pct:number,el:HTMLElement|null}[]} */
let uploadQueue = [];
let uploadBusy = false;
let uploadCancelRest = false;
/** @type {XMLHttpRequest|null} */
let uploadActiveXhr = null;
let uploadSeq = 0;

function appendFormExtras(fd) {
  if (!upform) return;
  [...upform.querySelectorAll('input,select,textarea')].forEach((el) => {
    if (!el.name || el.type === 'file') return;
    if ((el.type === 'checkbox' || el.type === 'radio') && !el.checked) return;
    fd.append(el.name, el.value);
  });
}

function httpUploadError(status) {
  if (status === 413) return '文件过大（网关拒绝）';
  if (status === 499) return '上传中断（网关超时），可重试或先去掉大图';
  if (status === 502 || status === 503 || status === 504) return '服务器暂时不可用，请稍后重试';
  if (status >= 500) return '服务器错误 HTTP ' + status;
  if (status === 401 || status === 403) return '没有上传权限';
  return '上传失败 HTTP ' + status;
}

function setRej(lines) {
  if (!rejBox) return;
  const arr = (lines || []).filter(Boolean);
  if (!arr.length) {
    rejBox.classList.remove('on');
    rejBox.innerHTML = '';
    return;
  }
  rejBox.classList.add('on');
  rejBox.innerHTML = arr.map((t) => `<div>${escHtml(t)}</div>`).join('');
}

function refreshUploadSummary() {
  if (!uqSum) return;
  const total = uploadQueue.length;
  const done = uploadQueue.filter((x) => x.status === 'ok').length;
  const fail = uploadQueue.filter((x) => x.status === 'fail').length;
  const cancel = uploadQueue.filter((x) => x.status === 'cancel').length;
  const run = uploadQueue.some((x) => ['prep', 'up', 'parse'].includes(x.status));
  const wait = uploadQueue.filter((x) => x.status === 'wait').length;
  let text = total ? `${done}/${total} 完成` : '准备上传';
  if (fail) text += ` · ${fail} 失败`;
  if (cancel) text += ` · ${cancel} 已取消`;
  if (run) text += wait ? ` · 排队还剩 ${wait} 个` : ' · 正在传当前文件';
  else if (wait) text += ` · 排队 ${wait}`;
  uqSum.textContent = text;
  // 只在还有「排队未传」时显示；全部成功/失败后必须隐藏
  if (uqCancelBtn) {
    const showCancel = uploadBusy && wait > 0 && !uploadCancelRest;
    uqCancelBtn.hidden = !showCancel;
  }
}

function resetUploadQueuePanel() {
  uploadQueue.forEach((x) => { try { x.el && x.el.remove(); } catch (_) {} });
  uploadQueue = [];
  if (uqList) uqList.innerHTML = '';
  if (uqBox) uqBox.hidden = true;
  if (uqCancelBtn) uqCancelBtn.hidden = true;
  setRej([]);
  if (uqSum) uqSum.textContent = '准备上传';
}

/** 本批结束后：成功项收起；只留失败便于重试。 */
function pruneFinishedUploadQueue() {
  if (uploadBusy) return;
  const keep = [];
  uploadQueue.forEach((x) => {
    if (x.status === 'fail') {
      keep.push(x);
      return;
    }
    try { x.el && x.el.remove(); } catch (_) {}
  });
  uploadQueue = keep;
  if (!uploadQueue.length) {
    if (uqBox) uqBox.hidden = true;
    if (uqCancelBtn) uqCancelBtn.hidden = true;
  }
  refreshUploadSummary();
}

function uploadNameKey(name) {
  return String(name || '')
    .trim()
    .toLowerCase()
    .replace(/\.(docx|pdf|txt|md|csv|ics|json|html)$/i, '');
}

/** 下方「已放入」里移除一条后，同步去掉队列里对应的成功项。 */
function syncUploadQueueAfterSourceRemoved(row) {
  if (uploadBusy) return;
  const title = (row && row.querySelector && row.querySelector('.nm b')
    ? row.querySelector('.nm b').textContent
    : '') || '';
  const key = uploadNameKey(title);
  const nLeft = document.querySelectorAll('#frows .frow').length;
  if (nLeft === 0) {
    resetUploadQueuePanel();
    return;
  }
  if (!key) {
    refreshUploadSummary();
    return;
  }
  uploadQueue = uploadQueue.filter((x) => {
    const same = uploadNameKey(x.name) === key
      || uploadNameKey(x.name).includes(key)
      || key.includes(uploadNameKey(x.name));
    if (same && (x.status === 'ok' || x.status === 'cancel')) {
      try { x.el && x.el.remove(); } catch (_) {}
      return false;
    }
    return true;
  });
  if (!uploadQueue.length && uqBox) uqBox.hidden = true;
  refreshUploadSummary();
}

function paintUploadItem(item) {
  if (!item.el) return;
  item.el.className = 'uq-item is-' + ({
    wait: 'wait',
    prep: 'run',
    up: 'run',
    parse: 'run',
    ok: 'ok',
    fail: 'fail',
    cancel: 'cancel',
  }[item.status] || 'wait');
  const st = item.el.querySelector('.uq-st');
  const meta = item.el.querySelector('.uq-meta');
  const bar = item.el.querySelector('.uq-bar');
  const barI = bar && bar.querySelector('i');
  const acts = item.el.querySelector('.uq-acts');
  const labels = {
    wait: '等待',
    prep: '准备中…',
    up: item.pct > 0 ? `上传中 ${item.pct}%` : '上传中…',
    parse: '解析入库中…',
    ok: '成功',
    fail: '失败',
    cancel: '已取消',
  };
  if (st) st.textContent = labels[item.status] || item.status;
  if (meta) {
    meta.textContent = item.msg || '';
    meta.hidden = !item.msg;
  }
  if (bar && barI) {
    const showBar = item.status === 'up' || item.status === 'parse' || item.status === 'prep';
    bar.hidden = !showBar;
    if (item.status === 'up' && item.pct > 0) {
      bar.classList.remove('is-indeterminate');
      barI.style.width = Math.max(2, Math.min(100, item.pct)) + '%';
    } else if (showBar) {
      bar.classList.add('is-indeterminate');
      barI.style.width = '';
    }
  }
  if (acts) {
    acts.innerHTML = '';
    if (item.status === 'fail') {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.textContent = '重试';
      btn.addEventListener('click', () => retryUploadItem(item.id));
      acts.appendChild(btn);
    }
  }
  refreshUploadSummary();
}

function ensureUploadQueueVisible() {
  if (uqBox) uqBox.hidden = false;
}

function addUploadItems(files) {
  ensureUploadQueueVisible();
  const added = [];
  for (const file of files) {
    const id = 'uq-' + (++uploadSeq);
    const li = document.createElement('li');
    li.className = 'uq-item is-wait';
    li.dataset.uqId = id;
    li.innerHTML = `
      <div class="uq-name" title="${escHtml(file.name)}">${escHtml(file.name)}</div>
      <div class="uq-st">等待</div>
      <div class="uq-acts"></div>
      <div class="uq-bar is-indeterminate" hidden><i></i></div>
      <div class="uq-meta" hidden></div>`;
    if (uqList) uqList.appendChild(li);
    const item = {
      id,
      file,
      name: file.name || '未命名',
      status: 'wait',
      msg: '',
      pct: 0,
      el: li,
    };
    uploadQueue.push(item);
    added.push(item);
  }
  refreshUploadSummary();
  return added;
}

/** 带进度回调的单文件上传 */
function uploadOneFile(file, { onProgress, onParse } = {}) {
  return new Promise((resolve) => {
    const fd = new FormData();
    appendFormExtras(fd);
    fd.append('files', file, file.name);
    const xhr = new XMLHttpRequest();
    uploadActiveXhr = xhr;
    let settled = false;
    const finish = (result) => {
      if (settled) return;
      settled = true;
      if (uploadActiveXhr === xhr) uploadActiveXhr = null;
      clearTimeout(timer);
      resolve(result);
    };
    const timer = setTimeout(() => {
      try { xhr.abort(); } catch (_) {}
      finish({ ok: false, error: '超时（超过 180 秒），可重试', timeout: true });
    }, UPLOAD_TIMEOUT_MS);

    xhr.open('POST', upform.action);
    xhr.withCredentials = true;
    xhr.setRequestHeader('Accept', 'application/json');
    xhr.setRequestHeader('X-Mesh-Ajax', '1');
    xhr.upload.onprogress = (ev) => {
      if (!onProgress) return;
      if (!ev.lengthComputable) {
        onProgress(-1);
        return;
      }
      onProgress(Math.round((ev.loaded / Math.max(1, ev.total)) * 100));
    };
    xhr.upload.onload = () => {
      if (onProgress) onProgress(100);
      if (onParse) onParse();
    };
    xhr.onabort = () => finish({ ok: false, error: '已取消', aborted: true });
    xhr.onerror = () => finish({ ok: false, error: '网络错误，请检查连接后重试' });
    xhr.onload = () => {
      let j = null;
      try { j = JSON.parse(xhr.responseText || ''); } catch (_) {}
      const status = xhr.status;
      if (status < 200 || status >= 300) {
        const detail = (j && j.errors && j.errors[0] && j.errors[0].error)
          || (j && j.error)
          || httpUploadError(status);
        finish({ ok: false, error: String(detail), status, json: j });
        return;
      }
      if (!j || !j.ok) {
        const detail = (j && j.errors && j.errors[0] && j.errors[0].error)
          || (j && j.error === 'empty' ? '没有读到有效文件' : (j && j.error))
          || '上传未成功';
        finish({ ok: false, error: String(detail), json: j, status });
        return;
      }
      finish({ ok: true, json: j, status });
    };
    xhr.send(fd);
  });
}

async function processUploadItem(item) {
  if (!item || item.status === 'ok') return;
  if (uploadCancelRest) {
    item.status = 'cancel';
    item.msg = '已取消';
    paintUploadItem(item);
    return;
  }
  const raw = item.file;
  if (!raw || !(raw.size > 0)) {
    item.status = 'fail';
    item.msg = '空文件';
    paintUploadItem(item);
    return;
  }
  if (raw.size > UPLOAD_MAX_BYTES) {
    item.status = 'fail';
    item.msg = `超过 80MB（${Math.round(raw.size / 1024 / 1024)}MB），请压缩或拆分后重试`;
    paintUploadItem(item);
    return;
  }

  item.status = 'prep';
  item.msg = /\.docx$/i.test(raw.name || '') && raw.size >= 1.5 * 1024 * 1024
    ? '正在去掉内嵌图…'
    : '准备中…';
  item.pct = 0;
  paintUploadItem(item);

  let file = raw;
  let stripped = false;
  try {
    const out = await stripDocxMediaClient(raw);
    if (out !== raw) {
      stripped = true;
      file = out;
      item.msg = '已去掉内嵌图，开始上传…';
      paintUploadItem(item);
    }
  } catch (_) {
    file = raw;
  }

  if (uploadCancelRest) {
    item.status = 'cancel';
    item.msg = '已取消';
    paintUploadItem(item);
    return;
  }

  item.status = 'up';
  item.msg = stripped ? '已去图，上传中…' : '';
  item.pct = 0;
  paintUploadItem(item);

  const result = await uploadOneFile(file, {
    onProgress: (pct) => {
      if (item.status !== 'up' && item.status !== 'parse') return;
      item.status = 'up';
      item.pct = pct < 0 ? 0 : pct;
      paintUploadItem(item);
    },
    onParse: () => {
      item.status = 'parse';
      item.pct = 100;
      item.msg = '服务端解析入库中…';
      paintUploadItem(item);
    },
  });

  if (result.aborted) {
    item.status = 'cancel';
    item.msg = '已取消';
    paintUploadItem(item);
    return;
  }
  if (!result.ok) {
    item.status = 'fail';
    item.msg = result.error || '上传失败';
    paintUploadItem(item);
    return;
  }
  const j = result.json || {};
  if (j.partial && j.errors && j.errors.length && !(j.sources || []).length) {
    item.status = 'fail';
    item.msg = j.errors[0].error || '没有读到有效内容';
    paintUploadItem(item);
    return;
  }
  item.status = 'ok';
  item.msg = stripped ? '已放入（上传前已去图）' : '';
  item.pct = 100;
  paintUploadItem(item);
  if (j.sources && j.sources.length) {
    prependSources(j.sources);
    A.sourcesDirty = true;
  }
}

async function drainUploadQueue() {
  if (uploadBusy) return;
  uploadBusy = true;
  uploadCancelRest = false;
  drop && drop.classList.add('busy', 'uploading');
  const h = $('#drop h3');
  if (h) h.textContent = '正在逐个放入文件…';
  refreshUploadSummary();

  try {
    while (true) {
      const next = uploadQueue.find((x) => x.status === 'wait');
      if (!next) break;
      if (uploadCancelRest) {
        uploadQueue.filter((x) => x.status === 'wait').forEach((x) => {
          x.status = 'cancel';
          x.msg = '已取消';
          paintUploadItem(x);
        });
        break;
      }
      if (h) h.textContent = `正在放入：${next.name}`;
      refreshUploadSummary();
      await processUploadItem(next);
    }
  } finally {
    uploadBusy = false;
    uploadActiveXhr = null;
    if (h) h.textContent = DROP_IDLE;
    drop && drop.classList.remove('busy', 'uploading');
    const ok = uploadQueue.filter((x) => x.status === 'ok').length;
    const fail = uploadQueue.filter((x) => x.status === 'fail').length;
    const cancel = uploadQueue.filter((x) => x.status === 'cancel').length;
    const failMsgs = uploadQueue
      .filter((x) => x.status === 'fail')
      .map((x) => `${x.name}：${x.msg || '失败'}`);
    setRej(failMsgs.slice(0, 8));
    if (ok && !fail && !cancel) toast(`已放入 ${ok} 个来源，类型与团队已自动识别`);
    else if (ok || fail || cancel) {
      let msg = `完成：成功 ${ok}`;
      if (fail) msg += ` · 失败 ${fail}`;
      if (cancel) msg += ` · 取消 ${cancel}`;
      toast(msg, fail ? 7000 : 4000);
    }
    // 全部成功则收起进度条；有失败则留下失败行方便重试
    if (!fail) pruneFinishedUploadQueue();
    else refreshUploadSummary();
  }
}

function enqueueFiles(fileList) {
  if (!A.canWrite) return;
  if (!upform) return;
  const files = [...(fileList || [])].filter(Boolean);
  if (!files.length) return;
  if (uploadBusy) {
    toast('正在上传中，请等本批结束后再拖入', 4000);
    return;
  }
  setRej([]);
  addUploadItems(files);
  drainUploadQueue();
}

async function retryUploadItem(id) {
  const item = uploadQueue.find((x) => x.id === id);
  if (!item || item.status !== 'fail') return;
  if (uploadBusy) {
    item.status = 'wait';
    item.msg = '将在本批结束后重试';
    item.pct = 0;
    paintUploadItem(item);
    return;
  }
  item.status = 'wait';
  item.msg = '';
  item.pct = 0;
  paintUploadItem(item);
  setRej([]);
  drainUploadQueue();
}

function cancelUploadRest() {
  if (!uploadBusy) return;
  const waiting = uploadQueue.filter((x) => x.status === 'wait').length;
  if (!waiting) {
    toast('没有还在排队的文件', 2500);
    refreshUploadSummary();
    return;
  }
  uploadCancelRest = true;
  // 只取消排队中的；当前正在传的这一份继续传完（避免半截入库）
  uploadQueue.filter((x) => x.status === 'wait').forEach((x) => {
    x.status = 'cancel';
    x.msg = '已取消（未上传）';
    paintUploadItem(x);
  });
  refreshUploadSummary();
  toast(`已取消 ${waiting} 个还未上传的文件；当前这份会传完`, 4000);
}

if (uqCancelBtn) uqCancelBtn.addEventListener('click', cancelUploadRest);

async function submitUpload() {
  if (!A.canWrite) return;
  if (!fi || !fi.files || !fi.files.length) return;
  const files = [...fi.files];
  try { fi.value = ''; } catch (_) {}
  enqueueFiles(files);
}

if (drop && fi) {
  drop.onclick = e => {
    if (e.target.closest('.rej') || e.target.closest('.upload-queue') || e.target === fi) return;
    if (uploadBusy) {
      toast('正在上传中，请稍候或点「取消剩余」', 3000);
      return;
    }
    fi.click();
  };
  drop.addEventListener('dragover', e => { e.preventDefault(); drop.classList.add('over'); });
  drop.addEventListener('dragleave', () => drop.classList.remove('over'));
  drop.addEventListener('drop', e => {
    e.preventDefault(); drop.classList.remove('over');
    if (!e.dataTransfer.files.length) return;
    enqueueFiles([...e.dataTransfer.files]);
  });
  fi.addEventListener('change', () => { if (fi.files.length) submitUpload(); });
}
const params = new URLSearchParams(location.search);
if (params.get('uploaded')) toast(`已放入 ${params.get('uploaded')} 个来源，类型与团队已自动识别`);
if (params.get('upload_error') === 'empty') toast('没有读到有效文件');

bindMetaSels();

const safebar = $('#safebar');
if (safebar) {
  const pop = $('#safepop');
  safebar.onclick = () => {
    const on = pop.classList.toggle('on');
    safebar.setAttribute('aria-expanded', on ? 'true' : 'false');
  };
  const sx = $('#safex'); if (sx) sx.onclick = () => { pop.classList.remove('on'); safebar.setAttribute('aria-expanded', 'false'); };
}

/* ---------- 第二步：真实管线 ---------- */
function ruleLi(x, i) {
  const byMap = { code: '代码执行', model: '抽取时随模型', defer: '生成预览时' };
  const by = byMap[x.by] || x.by || '';
  return `<li class="rule ${x.tier}${x.by === 'defer' ? ' defer' : ''}" data-i="${i}" data-by="${x.by || ''}"><span class="mk"></span><span><span class="k">${x.k}<span class="sk">${x.sk}</span><span class="sk" style="opacity:.6">${by}</span></span><span class="h">${x.h}</span></span><span class="r"></span></li>`;
}
function renderRules() {
  const proc = A.steps.filter(x => x.tier === 'proc'), design = A.steps.filter(x => x.tier === 'design');
  const deferN = design.filter(x => x.by === 'defer').length;
  $('#rules').innerHTML =
    `<details class="proc" id="procWrap" open><summary><span class="pk">文件处理</span><span class="ph">转写统计 · 清洗 · 去重，共 ${proc.length} 项</span><span class="pr" id="procR"></span></summary><ul class="plist">${proc.map((x, i) => ruleLi(x, i)).join('')}</ul></details>`
    + `<ul class="dlist">${design.map((x, i) => ruleLi(x, proc.length + i)).join('')}</ul>`
    + (deferN ? `<p class="muted" style="margin:8px 0 0;font-size:12px">灰色「生成预览时」步骤本轮挖掘不执行，不算完成。</p>` : '');
}
function paint(state) {
  const lis = $$('#rules .rule');
  const total = A.steps.filter(x => x.by !== 'defer').length || A.steps.length;
  const cur = state.cur;
  let doneActive = 0;
  lis.forEach((li, i) => {
    const step = A.steps[i] || {};
    const isDefer = step.by === 'defer';
    li.classList.remove('run', 'done', 'ok');
    const sk = step.sk;
    const r = state.results[sk];
    const rr = li.querySelector('.r');
    if (isDefer) {
      li.classList.add('defer');
      if (rr) rr.textContent = r || '生成预览时';
      return;
    }
    if (i < cur) { li.classList.add('ok'); doneActive += 1; }
    else if (i === cur) {
      if (state.done) { li.classList.add('ok'); doneActive += 1; }
      else li.classList.add('run');
    }
    if (r && rr) rr.textContent = r;
    if (i === cur && !state.done) li.scrollIntoView({ block: 'center', behavior: 'smooth' });
  });
  const pct = state.done ? 100 : Math.min(99, Math.round(((doneActive + (state.running ? 1 : 0)) / Math.max(1, total)) * 100));
  $('#pf').style.width = pct + '%';
  $('#ppct').textContent = pct + '%';
  const curStep = A.steps[cur];
  $('#pnow').textContent = state.error ? ('出错：' + state.error)
    : (state.done ? '挖掘完成（关系/五块合成在生成预览时）' : (curStep ? curStep.k : '准备就绪'));
}
function showBusy(msg, hint) {
  const el = $('#busy');
  if (!el) return;
  const title = $('#busyTitle');
  const h = $('#busyHint');
  if (title) title.textContent = msg || '处理中…';
  if (h && hint) h.textContent = hint;
  el.classList.add('on');
  document.body.classList.add('ai-busy');
}
function hideBusy() {
  const el = $('#busy');
  if (el) el.classList.remove('on');
  document.body.classList.remove('ai-busy');
}

async function cancelRunningJobs() {
  const opts = { method: 'POST', headers: JSON_HDR };
  await Promise.allSettled([
    fetch(`/admin/issue/${A.slug}/preview/cancel`, opts),
    fetch(`/admin/issue/${A.slug}/pipeline/cancel`, opts),
  ]);
  S.running = false;
  S.enteredPreview = false;
  setAutoPreview(false);
}

async function confirmCancelRestart(body) {
  return MeshDialog.confirm({
    title: '取消当前任务？',
    body: body || '将中断正在进行的挖掘/预览，并立刻重新开始。已写出的部分内容会保留。',
    okText: '取消并重来',
    cancelText: '继续等待',
  });
}

async function restartPreviewFlow({ remine } = {}) {
  const wantRemine = !!remine || !A.hasItems || A.sourcesDirty;
  await cancelRunningJobs();
  const t2 = $('#to2'); if (t2) t2.disabled = false;
  if (wantRemine) {
    setAutoPreview(!remine);
    showBusy(
      remine ? '正在重新挖掘…' : '正在挖掘与脱敏…',
      remine ? '完成后请再点「生成预览」' : '完成后将自动生成要点卡与草稿',
    );
    await runMining({
      force: true,
      reextract: !!remine && !!A.hasItems,
      skipConfirm: true,
    });
    return;
  }
  showBusy('正在生成要点卡与草稿…', '闸门通过后即可进页，请勿关闭页面');
  await startPreparePreview({ force: true });
}

async function poll() {
  try {
    const r = await fetch(`/admin/issue/${A.slug}/pipeline/status`, { headers: JSON_HDR });
    const st = await r.json();
    paint(st);
    if (S.autoPreviewAfterMining && st.cur >= 0) {
      const stepName = (A.steps[st.cur] && A.steps[st.cur].k) || '处理中';
      const detail = (st.results && A.steps[st.cur] && st.results[A.steps[st.cur].sk]) || '';
      showBusy('正在挖掘与脱敏…', detail ? `${stepName} · ${detail}` : stepName);
    }
    if (st.error) {
      S.running = false;
      setAutoPreview(false);
      hideBusy();
      toast('挖掘失败：' + st.error);
      $('#gen').style.display = '';
      const t2 = $('#to2'); if (t2) t2.disabled = false;
      return;
    }
    if (st.done) {
      S.running = false;
      if (S.autoPreviewAfterMining) {
        setAutoPreview(false);
        A.hasItems = true;
        A.sourcesDirty = false;
        showBusy('正在生成要点卡与草稿…', '完成后自动进入预览编辑页，请勿关闭页面');
        submitPreparePreview();
        return;
      }
      hideBusy();
      $('#gen').style.display = ''; $('#to3').style.display = '';
      $('#result').classList.add('on');
      const g = $('#resGrid');
      g.innerHTML = A.steps.filter(x => st.results[x.sk]).map(x =>
        `<div><b>${st.results[x.sk]}</b><span>${x.k}</span></div>`).join('');
      const res = st.resilience || {};
      const skipped = res.skipped || [];
      if (st.final_status === 'degraded' || skipped.length) {
        toast(
          '挖掘完成（部分跳过）：' + skipped.slice(0, 3).join('、')
            + (skipped.length > 3 ? '…' : '')
            + (res.retry_total ? '；自动重试 ' + res.retry_total + ' 次' : ''),
          6000,
        );
      } else {
        toast('挖掘与脱敏完成');
      }
      A.hasItems = true;
      A.hasDraft = false;
      A.draftStale = true;
      renderDots();
      renderReviewSummary();
      return;
    }
    setTimeout(poll, 900);
  } catch (e) {
    S.running = false;
    setAutoPreview(false);
    hideBusy();
    toast('状态查询失败');
    const t2 = $('#to2'); if (t2) t2.disabled = false;
    const g = $('#gen'); if (g) g.style.display = '';
  }
}
async function runMining(opts = {}) {
  const force = !!opts.force;
  if (S.running && !force) return;
  // reextract：显式重抽已完成来源；默认 false，避免大聚合文档反复卡在 1/7
  const reextract = opts.reextract !== undefined ? !!opts.reextract : !!(A.hasItems && force);
  if (A.hasItems && reextract && !opts.skipConfirm) {
    const ok = await MeshDialog.confirm({
      title: '重新挖掘',
      body: '当前已经有挖掘结果，再次执行会重跑所有来源（含大文档），可能很慢。确定继续吗？',
      okText: '重新挖掘',
      cancelText: '取消',
    });
    if (!ok) {
      setAutoPreview(false);
      hideBusy();
      const t2 = $('#to2'); if (t2) t2.disabled = false;
      return;
    }
  }
  if (S.running && force) S.running = false;
  S.running = true;
  $('#gen').style.display = 'none'; $('#to3').style.display = 'none';
  $('#result').classList.remove('on');
  $('#pnow').textContent = '启动中…';
  if (S.autoPreviewAfterMining) showBusy('正在挖掘与脱敏…', '大文件可能需要几分钟，请勿关闭页面');
  try {
    const r = await fetch(
      `/admin/issue/${A.slug}/pipeline/start?force=${force ? 1 : 0}&reextract=${reextract ? 1 : 0}`,
      { method: 'POST', headers: JSON_HDR },
    );
    if (!r.ok) {
      const j = await r.json().catch(() => ({}));
      throw new Error(j.detail || j.error || ('HTTP ' + r.status));
    }
  } catch (e) {
    S.running = false;
    setAutoPreview(false);
    hideBusy();
    toast('无法启动挖掘，请重试');
    $('#gen').style.display = '';
    const t2 = $('#to2'); if (t2) t2.disabled = false;
    return;
  }
  poll();
}
const to2 = $('#to2');
if (to2) to2.onclick = async () => {
  if (!A.canWrite) { toast('当前身份不能生成预览'); return; }
  if (!document.querySelectorAll('#frows .frow').length) {
    toast('请先放入素材');
    return;
  }
  if (document.body.classList.contains('ai-busy') || S.running) {
    const ok = await confirmCancelRestart(
      '当前任务仍在跑。取消后立刻按「生成预览」重新开始，不必等这次结束。',
    );
    if (!ok) return;
    await restartPreviewFlow({ remine: false });
    return;
  }
  to2.disabled = true;
  // 已有抽取结果且素材未变更：直接出预览，勿重跑 56 万字聚合文档
  if (A.hasItems && !A.sourcesDirty) {
    setAutoPreview(false);
    showBusy('正在生成要点卡与草稿…', '闸门通过后即可进页，请勿关闭页面');
    submitPreparePreview();
    return;
  }
  setAutoPreview(true);
  showBusy('正在挖掘与脱敏…', '完成后将自动生成要点卡与草稿');
  // force 仅用于抢占卡住任务；不重抽已 extracted 来源
  runMining({ force: true, reextract: false });
};
const remineBtn = $('#remine');
if (remineBtn) remineBtn.onclick = async () => {
  if (!A.canWrite) { toast('当前身份不能重新挖掘'); return; }
  if (!document.querySelectorAll('#frows .frow').length) {
    toast('请先放入素材');
    return;
  }
  if (document.body.classList.contains('ai-busy') || S.running) {
    const ok = await confirmCancelRestart(
      '当前任务仍在跑。取消后立刻重新挖掘（会重跑来源，可能较慢）。',
    );
    if (!ok) return;
    await restartPreviewFlow({ remine: true });
    return;
  }
  setAutoPreview(false);
  showBusy('正在重新挖掘…', '完成后请再点「生成预览」');
  await runMining({ force: true, reextract: !!A.hasItems });
};
const busyCancel = $('#busyCancelRestart');
if (busyCancel) busyCancel.onclick = async () => {
  if (!A.canWrite) return;
  const ok = await confirmCancelRestart();
  if (!ok) return;
  // 与再点「生成预览」一致：有结果则重出预览，否则先挖再出卡
  await restartPreviewFlow({ remine: false });
};
const gen = $('#gen');
if (gen) gen.onclick = () => runMining({
  force: document.body.classList.contains('ai-busy') || S.running,
  reextract: true,
});
const to3 = $('#to3'); if (to3) to3.onclick = () => { if (guardStep(2)) go(2, { scroll: true }); };
const to4 = $('#to4'); if (to4) to4.onclick = () => { if (guardStep(3)) go(3, { scroll: true }); };

/* ---------- AI 长任务：要点卡 / 草稿 loading ---------- */
$$('form.ai-job').forEach(form => {
  form.addEventListener('submit', async e => {
    if (form.dataset.submitting === '1') {
      e.preventDefault();
      return;
    }
    if (form.dataset.needItems === '1' && !A.hasItems) {
      e.preventDefault();
      toast('请先完成挖掘与脱敏');
      return;
    }
    const conf = form.dataset.confirm;
    if (conf) {
      e.preventDefault();
      if (form.dataset.confirming === '1') return;
      form.dataset.confirming = '1';
      try {
        const ok = await MeshDialog.confirm({
          title: '请确认',
          body: conf,
          okText: '继续',
          cancelText: '取消',
        });
        if (!ok) return;
        form.dataset.submitting = '1';
        const btn = form.querySelector('button[type="submit"]');
        if (btn) btn.disabled = true;
        showBusy(form.dataset.busy || 'AI 生成中…');
        form.submit();
      } finally {
        form.dataset.confirming = '0';
      }
      return;
    }
    form.dataset.submitting = '1';
    const btn = form.querySelector('button[type="submit"]');
    if (btn) btn.disabled = true;
    showBusy(form.dataset.busy || 'AI 生成中…');
  });
});

function bindMeshConfirms(root) {
  (root || document).querySelectorAll('form.js-confirm').forEach(form => {
    if (form.dataset.dlgBound) return;
    form.dataset.dlgBound = '1';
    form.addEventListener('submit', async e => {
      e.preventDefault();
      const ok = await MeshDialog.confirm({
        title: form.dataset.title || '请确认',
        body: form.dataset.body || '',
        okText: form.dataset.ok || '确定',
        cancelText: '取消',
        danger: true,
      });
      if (!ok) return;
      // 行内删除等：fetch 后改 DOM，不整页刷新
      if (form.classList.contains('js-ajax')) {
        const btn = form.querySelector('button[type="submit"]');
        if (btn) btn.disabled = true;
        try {
          const r = await fetch(form.action, {
            method: 'POST',
            headers: { Accept: 'application/json' },
            credentials: 'same-origin',
          });
          const data = await r.json().catch(() => ({}));
          if (!r.ok || data.ok === false) throw new Error((data && data.error) || (`HTTP ${r.status}`));
          if (form.classList.contains('js-clear-sources')) {
            clearSourceRowsUi({ deleted: data.deleted });
            toast(data.deleted != null ? `已移除 ${data.deleted} 个来源` : '已全部移除');
            return;
          }
          const row = form.closest('.frow');
          if (row) {
            syncUploadQueueAfterSourceRemoved(row);
            row.remove();
          }
          refreshSourceCount();
          A.sourcesDirty = true;
          if (btn) btn.disabled = false;
          toast('已移除');
        } catch (err) {
          if (btn) btn.disabled = false;
          toast(String(err.message || err));
        }
        return;
      }
      form.submit();
    });
  });
  (root || document).querySelectorAll('.js-confirm-click').forEach(btn => {
    if (btn.dataset.dlgBound) return;
    btn.dataset.dlgBound = '1';
    btn.addEventListener('click', async e => {
      e.preventDefault();
      const form = btn.closest('form');
      if (!form) return;
      const ok = await MeshDialog.confirm({
        title: btn.dataset.title || '请确认',
        body: btn.dataset.body || '',
        okText: btn.dataset.ok || '确定',
        cancelText: '取消',
      });
      if (ok) form.submit();
    });
  });
}
bindMeshConfirms();

/* ---------- 第四步：上线确认 ---------- */
const pub = $('#publish');
if (pub) {
  pub.onclick = async () => {
    if (!canEnter(3)) {
      toast('上线前检查未通过，请先处理红色项');
      return;
    }
    const ok = await MeshDialog.confirm({
      title: '确认上线',
      body: `上线后读者可见「${A.periodLabel || A.slug}」。此操作不可撤回。`,
      okText: '确认上线',
      cancelText: '再看看',
    });
    if (!ok) return;
    pub.disabled = true;
    try {
      const body = new URLSearchParams();
      const r = await fetch(`/admin/issue/${A.slug}/publish`, {
        method: 'POST',
        headers: {
          Accept: 'application/json',
          'Content-Type': 'application/x-www-form-urlencoded',
        },
        credentials: 'same-origin',
        body: body.toString(),
      });
      const data = await r.json().catch(() => ({}));
      if (!r.ok || data.ok === false) {
        throw new Error((data && data.error) || ('HTTP ' + r.status));
      }
      location.href = '/' + A.slug + '?published=1';
    } catch (err) {
      pub.disabled = false;
      await MeshDialog.alert({ title: '上线失败', body: String(err.message || err) });
    }
  };
}

/* ---------- 初始化 ---------- */
renderRules();
renderDots();
renderReviewSummary();
go(Math.min(S.step, 3));
restoreScroll();
if (A.flashErr) toast(A.flashErr);
// 若管线正在跑（例如刷新了页面），自动接上（仅写权限角色）
if (A.canWrite) {
  try {
    if (sessionStorage.getItem(AUTO_PREVIEW_KEY) === '1') S.autoPreviewAfterMining = true;
  } catch (_) {}
  fetch(`/admin/issue/${A.slug}/pipeline/status`, { headers: JSON_HDR }).then(r => r.json()).then(st => {
    if (st.running) {
      S.running = true;
      go(1, { scroll: true });
      if (S.autoPreviewAfterMining) showBusy('正在挖掘与脱敏…', '大文件可能需要几分钟，请勿关闭页面');
      poll();
    } else {
      // 中断/失败后刷新：清掉粘性 auto-preview，避免空弹窗
      if (st.error || st.final_status === 'interrupted') {
        setAutoPreview(false);
        hideBusy();
        if (st.error) toast(String(st.error).slice(0, 160), 8000);
      }
      if (st.cur >= 0) paint(st);
    }
  }).catch(() => {});
  fetch(`/admin/issue/${A.slug}/preview/status`, { headers: JSON_HDR }).then(r => r.json()).then(st => {
    if (st.running) {
      go(0, { scroll: true });
      showBusy(st.message || '正在生成要点卡与草稿…', '刷新后续跑中；骨架就绪后可进预览');
      pollPreview();
    } else if (st.preview_ready && st.preview_url && /preview_job=1/.test(location.search)) {
      location.href = st.preview_url;
    } else if (st.done && st.preview_url && /preview_job=1/.test(location.search)) {
      location.href = st.preview_url;
    }
  }).catch(() => {});
}

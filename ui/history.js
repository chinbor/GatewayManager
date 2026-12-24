/* PrismGate 异步任务历史查询独立模块（IIFE 隔离作用域，不污染 app.js 与原任务面板） */
(function (global) {
  'use strict';

  const KIND_LABELS = {
    image: '图片',
    video: '视频',
    audio: '音频',
  };

  const KNOWN_LOG_TABS = new Set([
    'aistudio2api',
    'gemini2api',
    'flowmusic2api',
    'flow2api',
    'vids2api',
    'muse2api',
    'grok2api',
    'manager',
  ]);

  const STATUS_META = {
    queued: { label: '排队中', badgeClass: 'v1-badge-run', group: 'active' },
    processing: { label: '处理中', badgeClass: 'v1-badge-run', group: 'active' },
    succeeded: { label: '已完成', badgeClass: 'v1-badge-ok', group: 'done' },
    failed: { label: '失败', badgeClass: 'v1-badge-err', group: 'failed' },
    cancelled: { label: '已取消', badgeClass: 'v1-badge-muted', group: 'done' },
  };

  const DEFAULT_CANCEL_NOTICE = '取消仅停止本机排队或等待，不等同于上游退款或返还已消耗额度。';
  const DEFAULT_COST_WARNING = '重新提交将作为全新任务发往上游网关，可能再次消耗对应平台的额度、积分或 Colab 计算单元。';

  function escHtml(value) {
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function getStatusMeta(status) {
    const key = String(status || '').toLowerCase();
    return STATUS_META[key] || { label: status ? String(status) : '未知', badgeClass: 'v1-badge-muted', group: 'done' };
  }

  function formatTimestamp(sec) {
    const n = Number(sec || 0);
    if (!Number.isFinite(n) || n <= 0) return '—';
    const d = new Date(n * 1000);
    const pad = (v) => String(v).padStart(2, '0');
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  }

  function formatDuration(ms) {
    if (ms === null || ms === undefined || Number.isNaN(Number(ms))) return '—';
    const v = Number(ms);
    if (v < 1000) return `${Math.max(0, Math.round(v))}ms`;
    if (v < 60000) return `${(v / 1000).toFixed(1)}s`;
    const mins = Math.floor(v / 60000);
    const secs = Math.round((v % 60000) / 1000);
    return `${mins}m${secs}s`;
  }

  function buildHistoryQuery(opts) {
    const params = new URLSearchParams();
    const q = opts || {};
    const tid = String(q.id || '').trim();
    if (tid) {
      params.set('id', tid);
      return params.toString();
    }
    const limit = Math.max(1, Math.min(100, Number(q.limit || 20) || 20));
    params.set('limit', String(limit));
    if (q.status && q.status !== 'all') params.set('status', String(q.status));
    if (q.kind && q.kind !== 'all') params.set('kind', String(q.kind));
    if (q.service && q.service !== 'all') params.set('service', String(q.service));
    if (q.before_ts !== undefined && q.before_ts !== null && q.before_ts !== '') {
      params.set('before_ts', String(q.before_ts));
      if (q.before_id) params.set('before_id', String(q.before_id));
    }
    return params.toString();
  }

  function resolveLogTabId(logTarget, doc) {
    const raw = String((logTarget && logTarget.service) || '').trim().toLowerCase();
    if (doc && typeof doc.querySelector === 'function' && raw) {
      const btn = doc.querySelector(`#logTabs .log-tab[data-sid="${raw}"]`);
      if (btn) return raw;
    }
    if (KNOWN_LOG_TABS.has(raw)) return raw;
    return 'manager';
  }

  function notifyUser(msg, ok) {
    if (typeof global.toast === 'function') {
      global.toast(msg, ok);
    }
  }

  async function copyText(text, okMsg) {
    const val = String(text || '').trim();
    if (!val) {
      notifyUser('暂无可复制内容', false);
      return false;
    }
    try {
      await navigator.clipboard.writeText(val);
      notifyUser(okMsg || '已复制', true);
      return true;
    } catch (_) {
      notifyUser('复制失败，请手动选中', false);
      return false;
    }
  }

  async function fetchJsonChecked(url, options) {
    const res = await fetch(url, options);
    let data = null;
    try {
      data = await res.json();
    } catch (_) {
      data = null;
    }
    if (!res.ok) {
      const msg = (data && ((data.error && data.error.message) || data.message || data.error)) || `HTTP ${res.status}`;
      const err = new Error(String(msg));
      err.status = res.status;
      throw err;
    }
    if (data && data.ok === false) {
      throw new Error(String(data.message || data.error || '请求失败'));
    }
    return data;
  }

  // 模块私有运行态（完全与 app.js 隔离）
  const state = {
    mounted: false,
    apiBase: '',
    panelEl: null,
    tabEl: null,
    retryOverlayEl: null,
    mode: 'page', // 'page' | 'id'
    queryId: '',
    statusFilter: 'all',
    kindFilter: 'all',
    serviceFilter: 'all',
    limit: 20,
    cursorStack: [null], // cursorStack[pageIndex] 为当前页请求游标
    pageIndex: 0,
    hasMore: false,
    nextCursor: null,
    total: 0,
    tasks: [],
    hasLoadedOnce: false,
    listSeq: 0,
    detailSeq: 0,
    currentDetail: null,
    retryTask: null,
    retrying: false,
    lastSubmittedTask: null,
    onJumpLog: null,
    onCloseHostModal: null,
  };

  function apiUrl(path) {
    return `${state.apiBase || ''}${path}`;
  }

  function renderPanelSkeleton(panelEl) {
    panelEl.innerHTML = `
      <div class="pg-hist-toolbar">
        <div class="pg-hist-search-row">
          <input class="pg-hist-id-input" id="pgHistIdInput" type="search" placeholder="输入完整任务 ID 精确查询（支持重启前历史）…" aria-label="按完整任务 ID 查询" />
          <button class="btn btn-sm btn-primary pg-hist-btn" id="pgHistBtnLookup" type="button">查询 ID</button>
          <button class="btn btn-sm pg-hist-btn" id="pgHistBtnClearId" type="button">清空</button>
          <button class="btn btn-sm pg-hist-btn" id="pgHistBtnRefresh" type="button">刷新</button>
        </div>
        <div class="pg-hist-filter-row">
          <select class="pg-hist-select" id="pgHistStatus" aria-label="按状态筛选">
            <option value="all">全部状态</option>
            <option value="active">进行中</option>
            <option value="failed">失败</option>
            <option value="succeeded">已完成</option>
            <option value="cancelled">已取消</option>
          </select>
          <select class="pg-hist-select" id="pgHistKind" aria-label="按类型筛选">
            <option value="all">全部类型</option>
            <option value="image">图片</option>
            <option value="video">视频</option>
            <option value="audio">音频</option>
          </select>
          <select class="pg-hist-select" id="pgHistService" aria-label="按网关筛选">
            <option value="all">全部网关</option>
            <option value="aistudio2api">AIStudio2API</option>
            <option value="gemini2api">Gemini2API</option>
            <option value="flow2api">Flow2API</option>
            <option value="flowmusic2api">FlowMusic2API</option>
            <option value="vids2api">Vids2API</option>
            <option value="muse2api">Muse2API</option>
            <option value="grok2api">Grok2API</option>
            <option value="colab">Colab</option>
          </select>
          <select class="pg-hist-select" id="pgHistLimit" aria-label="每页条数">
            <option value="10">每页 10 条</option>
            <option value="20" selected>每页 20 条</option>
            <option value="50">每页 50 条</option>
          </select>
        </div>
      </div>

      <div class="pg-hist-hint-bar">
        <span>本地 SQLite 持久化历史，重启后仍可按 ID 与时间分页查询；列表仅载摘要，详情按需读取。</span>
        <span>⚠️ 取消任务不等同于上游退款</span>
      </div>

      <div class="pg-hist-alert" id="pgHistError" role="alert" aria-live="polite" hidden>
        <span id="pgHistErrorText">加载历史失败</span>
        <button class="btn btn-sm pg-hist-btn" id="pgHistBtnErrorRetry" type="button">重试</button>
      </div>

      <div class="pg-hist-result-banner" id="pgHistRetrySuccess" role="status" aria-live="polite" hidden>
        <span id="pgHistRetrySuccessText"></span>
        <div style="display:inline-flex;gap:6px;">
          <button class="btn btn-sm pg-hist-btn" id="pgHistBtnOpenNewTask" type="button">查看新任务详情</button>
          <button class="btn btn-sm pg-hist-btn" id="pgHistBtnCopyNewTask" type="button">复制新 ID</button>
        </div>
      </div>

      <div class="pg-hist-list-view" id="pgHistListView">
        <div class="pg-hist-list" id="pgHistList">
          <div class="pg-hist-empty">点击「刷新」或切换到本页加载任务历史…</div>
        </div>
        <div class="pg-hist-pager" id="pgHistPager">
          <span id="pgHistPagerInfo">共 0 条</span>
          <div class="pg-hist-pager-actions">
            <button class="btn btn-sm pg-hist-btn" id="pgHistPrevBtn" type="button" disabled>◀ 上一页</button>
            <button class="btn btn-sm pg-hist-btn" id="pgHistNextBtn" type="button" disabled>下一页 ▶</button>
          </div>
        </div>
      </div>

      <div class="pg-hist-detail-view" id="pgHistDetailView" hidden></div>
    `;
  }

  function ensureRetryModal() {
    if (state.retryOverlayEl && document.body.contains(state.retryOverlayEl)) {
      return state.retryOverlayEl;
    }
    const existing = document.getElementById('pgHistRetryOverlay');
    if (existing) {
      state.retryOverlayEl = existing;
      return existing;
    }
    const el = document.createElement('div');
    el.id = 'pgHistRetryOverlay';
    el.className = 'pg-hist-retry-overlay';
    el.setAttribute('role', 'dialog');
    el.setAttribute('aria-modal', 'true');
    el.setAttribute('aria-label', '重试参数预览与确认');
    el.innerHTML = `
      <div class="pg-hist-retry-dialog">
        <div class="pg-hist-retry-head">
          <span>🔁 重试参数预览与确认</span>
          <button class="btn btn-sm pg-hist-btn" id="pgHistRetryCloseBtn" type="button">✕ 关闭</button>
        </div>
        <div class="pg-hist-retry-body" id="pgHistRetryBody"></div>
        <div class="pg-hist-retry-foot">
          <button class="btn btn-sm pg-hist-btn" id="pgHistRetryCancelBtn" type="button">取消</button>
          <button class="btn btn-sm btn-primary pg-hist-btn" id="pgHistRetryConfirmBtn" type="button" disabled>确认提交重试</button>
        </div>
      </div>
    `;
    el.addEventListener('click', (ev) => {
      if (ev.target === el) closeRetryModal();
    });
    document.body.appendChild(el);
    el.querySelector('#pgHistRetryCloseBtn').addEventListener('click', closeRetryModal);
    el.querySelector('#pgHistRetryCancelBtn').addEventListener('click', closeRetryModal);
    el.querySelector('#pgHistRetryConfirmBtn').addEventListener('click', confirmSubmitRetry);
    state.retryOverlayEl = el;
    return el;
  }

  function setError(message) {
    const bar = state.panelEl && state.panelEl.querySelector('#pgHistError');
    const txt = state.panelEl && state.panelEl.querySelector('#pgHistErrorText');
    if (!bar) return;
    if (message) {
      if (txt) txt.textContent = message;
      bar.hidden = false;
    } else {
      bar.hidden = true;
    }
  }

  function showRetrySuccessBanner(newTask) {
    state.lastSubmittedTask = newTask || null;
    const banner = state.panelEl && state.panelEl.querySelector('#pgHistRetrySuccess');
    const txt = state.panelEl && state.panelEl.querySelector('#pgHistRetrySuccessText');
    if (!banner || !txt) return;
    if (!newTask || !newTask.id) {
      banner.hidden = true;
      return;
    }
    txt.textContent = `已重新提交新任务：${newTask.id}（${newTask.service || '-'}/${newTask.model || '-'}，状态：排队中）`;
    banner.hidden = false;
  }

  function showListView() {
    if (!state.panelEl) return;
    const listView = state.panelEl.querySelector('#pgHistListView');
    const detailView = state.panelEl.querySelector('#pgHistDetailView');
    if (listView) listView.hidden = false;
    if (detailView) detailView.hidden = true;
    state.currentDetail = null;
  }

  function renderList() {
    if (!state.panelEl) return;
    const listEl = state.panelEl.querySelector('#pgHistList');
    const infoEl = state.panelEl.querySelector('#pgHistPagerInfo');
    const prevBtn = state.panelEl.querySelector('#pgHistPrevBtn');
    const nextBtn = state.panelEl.querySelector('#pgHistNextBtn');
    if (!listEl) return;

    const tasks = Array.isArray(state.tasks) ? state.tasks : [];
    if (!tasks.length) {
      listEl.innerHTML = state.mode === 'id'
        ? `<div class="pg-hist-empty">未找到任务 ID：<code>${escHtml(state.queryId)}</code></div>`
        : '<div class="pg-hist-empty">当前筛选条件下暂无历史任务</div>';
    } else {
      listEl.innerHTML = tasks.map((t) => {
        const fullId = String(t.id || '');
        const shortId = fullId.slice(0, 8) || '—';
        const stMeta = getStatusMeta(t.status);
        const kindLabel = KIND_LABELS[String(t.kind || '').toLowerCase()] || String(t.kind || '');
        const isFailed = stMeta.group === 'failed';
        const isCancelled = String(t.status || '').toLowerCase() === 'cancelled';
        const primaryText = (isFailed || isCancelled)
          ? (t.error_preview || t.prompt_preview || (isCancelled ? '用户已取消' : '任务执行失败'))
          : (t.prompt_preview || '（无提示词）');
        const reqAliasHint = t.requested_model && t.requested_model !== t.model
          ? `<span class="v1-badge-tag" title="原始请求模型">请求: ${escHtml(t.requested_model)}</span>`
          : '';
        const logTarget = t.log_target || { service: 'manager', label: '管家', filter_hint: '' };
        const logBtnHtml = isFailed
          ? `<button class="btn btn-sm pg-hist-btn pg-hist-jump-log-btn" type="button" data-task-id="${escHtml(fullId)}" title="跳转到 ${escHtml(logTarget.label)} 日志">📋 看日志</button>`
          : '';
        const cancelSub = isCancelled
          ? `<div class="pg-hist-sub-note">${escHtml(t.cancel_notice || DEFAULT_CANCEL_NOTICE)}</div>`
          : '';
        return `
          <div class="pg-hist-row ${isFailed ? 'is-failed' : ''}" data-task-id="${escHtml(fullId)}" data-task-status="${escHtml(t.status || '')}">
            <div class="pg-hist-row-main">
              <div class="pg-hist-row-meta">
                <span class="${stMeta.badgeClass}">${escHtml(stMeta.label)}</span>
                ${kindLabel ? `<span class="v1-badge-tag">${escHtml(kindLabel)}</span>` : ''}
                <strong class="pg-hist-model">${escHtml(t.service || '-')}/${escHtml(t.model || '-')}</strong>
                ${reqAliasHint}
                <span class="pg-hist-time">${escHtml(formatTimestamp(t.created_at))} · ${escHtml(formatDuration(t.duration_ms))}</span>
              </div>
              <div class="pg-hist-summary-text ${isFailed ? 'is-error' : ''}" title="${escHtml(primaryText)}">${isFailed ? '错误：' : ''}${escHtml(primaryText)}</div>
              ${cancelSub}
            </div>
            <div class="pg-hist-row-actions">
              <button class="btn btn-sm pg-hist-btn pg-hist-detail-btn" type="button" data-task-id="${escHtml(fullId)}">详情</button>
              ${logBtnHtml}
              <button class="pg-hist-id-copy" type="button" data-copy-id="${escHtml(fullId)}" title="复制完整任务 ID：${escHtml(fullId)}">${escHtml(shortId)} · 复制ID</button>
            </div>
          </div>
        `;
      }).join('');
    }

    if (infoEl) {
      if (state.mode === 'id') {
        infoEl.textContent = tasks.length
          ? `精确查询结果：命中 1 条（ID: ${state.queryId}）`
          : `精确查询结果：未命中（ID: ${state.queryId}）`;
      } else {
        infoEl.textContent = `共 ${state.total} 条 · 第 ${state.pageIndex + 1} 页（当前 ${tasks.length} 条）`;
      }
    }
    if (prevBtn) prevBtn.disabled = state.mode === 'id' || state.pageIndex <= 0;
    if (nextBtn) nextBtn.disabled = state.mode === 'id' || !state.hasMore || !state.nextCursor;
  }

  async function loadPage(resetPaging) {
    if (!state.mounted || !state.panelEl) return;
    if (resetPaging) {
      state.cursorStack = [null];
      state.pageIndex = 0;
      state.nextCursor = null;
      state.hasMore = false;
    }

    const reqSeq = ++state.listSeq;
    setError('');
    const listEl = state.panelEl.querySelector('#pgHistList');
    if (listEl && !state.hasLoadedOnce) {
      listEl.innerHTML = '<div class="pg-hist-empty">正在加载历史任务…</div>';
    }

    const curCursor = state.mode === 'page' ? state.cursorStack[state.pageIndex] : null;
    const qs = buildHistoryQuery({
      id: state.mode === 'id' ? state.queryId : '',
      limit: state.limit,
      status: state.statusFilter,
      kind: state.kindFilter,
      service: state.serviceFilter,
      before_ts: curCursor ? curCursor.before_ts : '',
      before_id: curCursor ? curCursor.before_id : '',
    });

    try {
      const data = await fetchJsonChecked(apiUrl(`/api/v1-gateway/history?${qs}`));
      if (reqSeq !== state.listSeq) return;
      state.tasks = Array.isArray(data.tasks) ? data.tasks : [];
      state.total = Number(data.total || 0);
      state.hasMore = Boolean(data.has_more);
      state.nextCursor = data.next_cursor || null;
      state.hasLoadedOnce = true;
      renderList();
    } catch (e) {
      if (reqSeq !== state.listSeq) return;
      setError(`加载任务历史失败：${(e && e.message) ? e.message : '网络异常'}`);
      if (!state.hasLoadedOnce && listEl) {
        listEl.innerHTML = '<div class="pg-hist-empty">加载失败，请点击上方「重试」</div>';
      }
    }
  }

  function renderDetailView(task) {
    if (!state.panelEl || !task) return;
    const listView = state.panelEl.querySelector('#pgHistListView');
    const detailView = state.panelEl.querySelector('#pgHistDetailView');
    if (!detailView) return;

    const stMeta = getStatusMeta(task.status);
    const kindLabel = KIND_LABELS[String(task.kind || '').toLowerCase()] || String(task.kind || '');
    const logTarget = task.log_target || { service: 'manager', label: '管家', filter_hint: '' };
    const isFailed = stMeta.group === 'failed';
    const isCancelled = String(task.status || '').toLowerCase() === 'cancelled';
    const attempts = Array.isArray(task.attempts) ? task.attempts : [];
    const ms = task.media_summary || {};
    const counts = ms.counts || {};
    const retryPreview = task.retry_preview || {};

    const mediaLinksHtml = ['images', 'videos', 'audios'].map((mKey) => {
      const arr = Array.isArray(ms[mKey]) ? ms[mKey] : [];
      if (!arr.length) return '';
      const labelMap = { images: '图片', videos: '视频', audios: '音频' };
      const itemsHtml = arr.map((item) => {
        if (item.omitted) {
          return `<div>• ${labelMap[mKey]} #${item.index + 1}：${escHtml(item.note || '内联媒体已省略')}（${Math.round((item.size_bytes || 0) / 1024)} KB）</div>`;
        }
        if (item.url && !item.inline) {
          return `<div>• ${labelMap[mKey]} #${item.index + 1}：<a class="pg-hist-media-link" href="${escHtml(item.url)}" target="_blank" rel="noopener noreferrer">${escHtml(item.url)}</a></div>`;
        }
        return `<div>• ${labelMap[mKey]} #${item.index + 1}：内联媒体数据（已生成）</div>`;
      }).join('');
      return itemsHtml;
    }).filter(Boolean).join('');

    const attemptsHtml = attempts.length
      ? `
        <div class="pg-hist-box">
          <div class="pg-hist-box-title">上游尝试链路（${attempts.length} 次）</div>
          <div class="pg-hist-attempts">
            ${attempts.map((a, idx) => `
              <div class="pg-hist-attempt-item">
                <span>#${idx + 1}</span>
                <span class="${a.ok ? 'v1-badge-ok' : 'v1-badge-err'}">${a.ok ? '成功' : '失败'}</span>
                <strong>${escHtml(a.service || '-')}/${escHtml(a.model || '-')}</strong>
                ${a.error ? `<span class="pg-hist-summary-text is-error">${escHtml(a.error)}</span>` : ''}
              </div>
            `).join('')}
          </div>
        </div>
      `
      : '';

    const cancelHtml = isCancelled
      ? `
        <div class="pg-hist-box is-warn" id="pgHistCancelNotice">
          <div class="pg-hist-box-title">⚠️ 取消说明</div>
          <div>${escHtml(task.cancel_notice || DEFAULT_CANCEL_NOTICE)}</div>
        </div>
      `
      : '';

    const errHtml = (task.error && !isCancelled)
      ? `
        <div class="pg-hist-box is-error" id="pgHistDetailError">
          <div class="pg-hist-box-title">
            <span>错误详情</span>
            <button class="btn btn-sm pg-hist-btn" id="pgHistDetailErrLogBtn" type="button">📋 跳到 ${escHtml(logTarget.label)} 日志</button>
          </div>
          <pre class="pg-hist-pre">${escHtml(task.error)}</pre>
        </div>
      `
      : '';

    const textHtml = task.text
      ? `
        <div class="pg-hist-box">
          <div class="pg-hist-box-title">文本输出</div>
          <pre class="pg-hist-pre">${escHtml(task.text)}</pre>
        </div>
      `
      : '';

    const mediaSummaryTitle = `输出媒体摘要（图 ${counts.images || 0} / 视 ${counts.videos || 0} / 音 ${counts.audios || 0}）`;
    const retryBtnLabel = retryPreview.can_retry ? '🔁 预览参数并重试' : '🔁 查看重试参数（不可直接重试）';

    detailView.innerHTML = `
      <div class="pg-hist-detail-head">
        <button class="btn btn-sm pg-hist-btn" id="pgHistBackBtn" type="button">← 返回列表</button>
        <div class="pg-hist-detail-actions">
          <button class="btn btn-sm pg-hist-btn" id="pgHistDetailCopyIdBtn" type="button">复制完整 ID</button>
          <button class="btn btn-sm pg-hist-btn" id="pgHistDetailLogBtn" type="button">📋 查看${escHtml(logTarget.label)}日志</button>
          <button class="btn btn-sm ${retryPreview.can_retry ? 'btn-primary' : ''} pg-hist-btn" id="pgHistDetailRetryBtn" type="button">${retryBtnLabel}</button>
        </div>
      </div>

      <div class="pg-hist-detail-grid">
        <div class="pg-hist-kv">
          <span class="pg-hist-kv-label">任务 ID</span>
          <span class="pg-hist-kv-val mono" id="pgHistDetailId">${escHtml(task.id)}</span>
        </div>
        <div class="pg-hist-kv">
          <span class="pg-hist-kv-label">状态 / 类型</span>
          <span class="pg-hist-kv-val">
            <span class="${stMeta.badgeClass}">${escHtml(stMeta.label)}</span>
            <span class="v1-badge-tag">${escHtml(kindLabel)}</span>
            ${task.failover ? '<span class="v1-badge-tag">已容灾切换</span>' : ''}
          </span>
        </div>
        <div class="pg-hist-kv">
          <span class="pg-hist-kv-label">执行网关 / 模型</span>
          <span class="pg-hist-kv-val mono">${escHtml(task.service || '-')}/${escHtml(task.model || '-')}</span>
        </div>
        <div class="pg-hist-kv">
          <span class="pg-hist-kv-label">原始请求模型</span>
          <span class="pg-hist-kv-val mono">${escHtml(task.requested_model || task.model || '—')}</span>
        </div>
        <div class="pg-hist-kv">
          <span class="pg-hist-kv-label">创建时间 / 耗时</span>
          <span class="pg-hist-kv-val mono">${escHtml(formatTimestamp(task.created_at))}（${escHtml(formatDuration(task.duration_ms))}）</span>
        </div>
        <div class="pg-hist-kv">
          <span class="pg-hist-kv-label">最后更新${task.video_media_id ? ' / video_media_id' : ''}</span>
          <span class="pg-hist-kv-val mono">${escHtml(formatTimestamp(task.updated_at))}${task.video_media_id ? ` · ${escHtml(task.video_media_id)}` : ''}</span>
        </div>
      </div>

      ${cancelHtml}
      ${errHtml}

      <div class="pg-hist-box">
        <div class="pg-hist-box-title">完整提示词</div>
        <pre class="pg-hist-pre" id="pgHistDetailPrompt">${escHtml(task.prompt || '（无提示词）')}</pre>
      </div>

      ${textHtml}
      ${attemptsHtml}

      <div class="pg-hist-box">
        <div class="pg-hist-box-title">${escHtml(mediaSummaryTitle)}</div>
        <div class="pg-hist-media-list">${mediaLinksHtml || '<span class="pg-hist-sub-note">无输出媒体</span>'}</div>
      </div>
    `;

    if (listView) listView.hidden = true;
    detailView.hidden = false;

    detailView.querySelector('#pgHistBackBtn').addEventListener('click', showListView);
    detailView.querySelector('#pgHistDetailCopyIdBtn').addEventListener('click', () => {
      copyText(task.id, `已复制完整任务 ID：${task.id.slice(0, 12)}${task.id.length > 12 ? '…' : ''}`);
    });
    detailView.querySelector('#pgHistDetailLogBtn').addEventListener('click', () => jumpToLog(logTarget, isFailed));
    const errLogBtn = detailView.querySelector('#pgHistDetailErrLogBtn');
    if (errLogBtn) {
      errLogBtn.addEventListener('click', () => jumpToLog(logTarget, true));
    }
    detailView.querySelector('#pgHistDetailRetryBtn').addEventListener('click', () => openRetryModal(task));
  }

  async function openDetail(taskId) {
    const tid = String(taskId || '').trim();
    if (!tid || !state.panelEl) return;
    const reqSeq = ++state.detailSeq;
    setError('');
    try {
      const data = await fetchJsonChecked(apiUrl(`/api/v1-gateway/history/${encodeURIComponent(tid)}`));
      if (reqSeq !== state.detailSeq) return;
      state.currentDetail = data.task || null;
      if (!state.currentDetail) {
        setError(`未找到任务 ID：${tid}`);
        return;
      }
      renderDetailView(state.currentDetail);
    } catch (e) {
      if (reqSeq !== state.detailSeq) return;
      setError(`读取任务详情失败：${(e && e.message) ? e.message : '网络异常'}`);
    }
  }

  function jumpToLog(logTarget, preferErrorsOnly) {
    const target = logTarget || { service: 'manager', label: '管家', filter_hint: '' };
    const sid = resolveLogTabId(target, document);

    if (typeof state.onJumpLog === 'function') {
      state.onJumpLog({ service: sid, label: target.label || sid, filter_hint: target.filter_hint || '', preferErrorsOnly: !!preferErrorsOnly });
      return;
    }

    // 关闭外层聚合弹窗，便于用户立即查看底部实时日志抽屉
    if (typeof state.onCloseHostModal === 'function') {
      state.onCloseHostModal();
    } else if (typeof global.closeV1Gateway === 'function') {
      global.closeV1Gateway();
    } else {
      const ov = document.getElementById('v1Overlay');
      if (ov) ov.classList.remove('show');
    }

    const filterInput = document.getElementById('logFilterInput');
    if (filterInput) {
      filterInput.value = target.filter_hint || '';
    }
    const errOnlyCb = document.getElementById('logErrorsOnly');
    if (errOnlyCb) {
      errOnlyCb.checked = false;
    }

    if (typeof global.selectLogTab === 'function') {
      global.selectLogTab(sid, true);
    } else if (typeof global.toggleLogDrawer === 'function') {
      global.toggleLogDrawer(true);
    }

    const drawer = document.getElementById('logDrawer');
    if (drawer && typeof drawer.scrollIntoView === 'function') {
      try { drawer.scrollIntoView({ behavior: 'smooth', block: 'end' }); } catch (_) {}
    }

    const hintMsg = target.filter_hint ? `（已按「${target.filter_hint}」过滤）` : '';
    const fallbackNote = target.is_fallback ? '（该任务归属管家事件日志）' : '';
    notifyUser(`已跳转到 ${target.label || sid} 日志${hintMsg}${fallbackNote}`, true);
  }

  function openRetryModal(task) {
    if (!task) return;
    state.retryTask = task;
    const overlay = ensureRetryModal();
    const bodyEl = overlay.querySelector('#pgHistRetryBody');
    const confirmBtn = overlay.querySelector('#pgHistRetryConfirmBtn');
    const preview = task.retry_preview || {};
    const canRetry = Boolean(preview.can_retry && preview.endpoint && preview.payload);
    const warnings = Array.isArray(preview.warnings) && preview.warnings.length
      ? preview.warnings
      : [preview.cost_warning || DEFAULT_COST_WARNING];
    const blocking = Array.isArray(preview.blocking_reasons) ? preview.blocking_reasons : [];
    const missing = Array.isArray(preview.missing_fields) ? preview.missing_fields : [];
    const previewParams = preview.payload || preview.preview_params || {};

    const blockingHtml = !canRetry
      ? `
        <div class="pg-hist-box is-error" id="pgHistRetryBlocked">
          <div class="pg-hist-box-title">⛔ 无法完整恢复参数，已禁止直接重试</div>
          <ul class="pg-hist-warn-list">
            ${(blocking.length ? blocking : ['缺少可重放的完整请求参数快照']).map((r) => `<li>${escHtml(r)}</li>`).join('')}
          </ul>
          ${missing.length ? `
            <div style="margin-top:4px;font-size:11.5px;">
              <strong>未保存/已剥离字段：</strong>
              ${missing.map((m) => `${escHtml(m.field)}（${Number(m.count || 1)} 项：${escHtml(m.reason || '')}）`).join('；')}
            </div>
          ` : ''}
          <div style="margin-top:4px;font-size:11.5px;">请回到原调用方补充完整参数后再重新提交，避免错误扣费或结果不一致。</div>
        </div>
      `
      : '';

    bodyEl.innerHTML = `
      <div class="pg-hist-box is-warn" id="pgHistRetryWarnings">
        <div class="pg-hist-box-title">⚠️ 额度与计费风险提示</div>
        <ul class="pg-hist-warn-list">
          ${warnings.map((w) => `<li>${escHtml(w)}</li>`).join('')}
        </ul>
      </div>

      ${blockingHtml}

      <div class="pg-hist-box">
        <div class="pg-hist-box-title">
          <span>目标提交接口</span>
          <code style="font-family:ui-monospace,Consolas,monospace;">${escHtml(preview.method || 'POST')} ${escHtml(preview.endpoint || '（未知）')}</code>
        </div>
        <div class="pg-hist-sub-note">将复用当前聚合网关 /v1 接口与鉴权配置提交全新异步任务（下方预览已脱敏，不含 API Key 与内联大媒体）。</div>
      </div>

      <div class="pg-hist-box">
        <div class="pg-hist-box-title">即将提交的参数预览</div>
        <pre class="pg-hist-code-box" id="pgHistRetryPayloadPre">${escHtml(JSON.stringify(previewParams, null, 2))}</pre>
      </div>
    `;

    confirmBtn.disabled = !canRetry || state.retrying;
    confirmBtn.textContent = canRetry ? '确认提交重试' : '不可重试（参数不完整）';
    overlay.classList.add('show');
    const closeBtn = overlay.querySelector('#pgHistRetryCloseBtn');
    if (closeBtn && typeof closeBtn.focus === 'function') closeBtn.focus();
  }

  function closeRetryModal() {
    if (!state.retryOverlayEl) return;
    state.retryOverlayEl.classList.remove('show');
    state.retryTask = null;
  }

  async function resolveV1AuthHeaders() {
    const headers = { 'Content-Type': 'application/json' };
    const gwResp = await fetchJsonChecked(apiUrl('/api/v1-gateway'));
    const gw = gwResp && gwResp.gateway ? gwResp.gateway : null;
    if (gw && gw.auth_required && gw.api_key) {
      headers.Authorization = `Bearer ${String(gw.api_key).trim()}`;
    }
    return headers;
  }

  async function confirmSubmitRetry() {
    if (state.retrying || !state.retryTask) return;
    const preview = state.retryTask.retry_preview || {};
    if (!preview.can_retry || !preview.endpoint || !preview.payload) {
      notifyUser('参数不完整，已阻止重试', false);
      return;
    }

    const overlay = state.retryOverlayEl;
    const confirmBtn = overlay && overlay.querySelector('#pgHistRetryConfirmBtn');
    state.retrying = true;
    if (confirmBtn) {
      confirmBtn.disabled = true;
      confirmBtn.textContent = '提交中…';
    }

    try {
      const headers = await resolveV1AuthHeaders();
      const created = await fetchJsonChecked(apiUrl(preview.endpoint), {
        method: 'POST',
        headers,
        body: JSON.stringify(preview.payload),
      });
      closeRetryModal();
      showRetrySuccessBanner(created);
      notifyUser(`重试任务已提交：${created.id || ''}`, true);
      state.mode = 'page';
      state.queryId = '';
      const idInput = state.panelEl && state.panelEl.querySelector('#pgHistIdInput');
      if (idInput) idInput.value = '';
      showListView();
      await loadPage(true);
    } catch (e) {
      notifyUser(`重试提交失败：${(e && e.message) ? e.message : '网络异常'}`, false);
    } finally {
      state.retrying = false;
      if (confirmBtn && state.retryOverlayEl && state.retryOverlayEl.classList.contains('show')) {
        const stillCan = Boolean(state.retryTask && state.retryTask.retry_preview && state.retryTask.retry_preview.can_retry);
        confirmBtn.disabled = !stillCan;
        confirmBtn.textContent = stillCan ? '确认提交重试' : '不可重试（参数不完整）';
      }
    }
  }

  function bindPanelEvents(panelEl) {
    const idInput = panelEl.querySelector('#pgHistIdInput');
    const lookupBtn = panelEl.querySelector('#pgHistBtnLookup');
    const clearBtn = panelEl.querySelector('#pgHistBtnClearId');
    const refreshBtn = panelEl.querySelector('#pgHistBtnRefresh');
    const errRetryBtn = panelEl.querySelector('#pgHistBtnErrorRetry');
    const statusSel = panelEl.querySelector('#pgHistStatus');
    const kindSel = panelEl.querySelector('#pgHistKind');
    const serviceSel = panelEl.querySelector('#pgHistService');
    const limitSel = panelEl.querySelector('#pgHistLimit');
    const prevBtn = panelEl.querySelector('#pgHistPrevBtn');
    const nextBtn = panelEl.querySelector('#pgHistNextBtn');
    const listEl = panelEl.querySelector('#pgHistList');
    const openNewBtn = panelEl.querySelector('#pgHistBtnOpenNewTask');
    const copyNewBtn = panelEl.querySelector('#pgHistBtnCopyNewTask');

    const triggerLookup = () => {
      const val = String(idInput.value || '').trim();
      showListView();
      if (!val) {
        state.mode = 'page';
        state.queryId = '';
        loadPage(true);
        return;
      }
      state.mode = 'id';
      state.queryId = val;
      loadPage(true);
    };

    lookupBtn.addEventListener('click', triggerLookup);
    idInput.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter') {
        ev.preventDefault();
        triggerLookup();
      }
    });

    clearBtn.addEventListener('click', () => {
      idInput.value = '';
      state.mode = 'page';
      state.queryId = '';
      showListView();
      loadPage(true);
    });

    refreshBtn.addEventListener('click', () => {
      if (state.currentDetail && state.currentDetail.id) {
        openDetail(state.currentDetail.id);
      } else {
        loadPage(false);
      }
    });

    errRetryBtn.addEventListener('click', () => {
      if (state.currentDetail && state.currentDetail.id) {
        openDetail(state.currentDetail.id);
      } else {
        loadPage(false);
      }
    });

    const onFilterChanged = () => {
      state.statusFilter = statusSel.value || 'all';
      state.kindFilter = kindSel.value || 'all';
      state.serviceFilter = serviceSel.value || 'all';
      state.limit = Number(limitSel.value || 20) || 20;
      if (state.mode === 'id') {
        idInput.value = '';
        state.mode = 'page';
        state.queryId = '';
      }
      showListView();
      loadPage(true);
    };

    statusSel.addEventListener('change', onFilterChanged);
    kindSel.addEventListener('change', onFilterChanged);
    serviceSel.addEventListener('change', onFilterChanged);
    limitSel.addEventListener('change', onFilterChanged);

    prevBtn.addEventListener('click', () => {
      if (state.pageIndex <= 0) return;
      state.pageIndex -= 1;
      loadPage(false);
    });

    nextBtn.addEventListener('click', () => {
      if (!state.hasMore || !state.nextCursor) return;
      state.pageIndex += 1;
      state.cursorStack[state.pageIndex] = state.nextCursor;
      loadPage(false);
    });

    listEl.addEventListener('click', (ev) => {
      const target = ev.target && ev.target.closest ? ev.target.closest('button') : null;
      if (!target) return;
      if (target.classList.contains('pg-hist-detail-btn')) {
        openDetail(target.dataset.taskId);
        return;
      }
      if (target.classList.contains('pg-hist-jump-log-btn')) {
        const tid = target.dataset.taskId;
        const matched = state.tasks.find((item) => item.id === tid);
        jumpToLog(matched && matched.log_target, true);
        return;
      }
      if (target.classList.contains('pg-hist-id-copy')) {
        const cid = target.dataset.copyId || '';
        copyText(cid, `已复制完整任务 ID：${cid.slice(0, 12)}${cid.length > 12 ? '…' : ''}`);
      }
    });

    openNewBtn.addEventListener('click', () => {
      if (state.lastSubmittedTask && state.lastSubmittedTask.id) {
        openDetail(state.lastSubmittedTask.id);
      }
    });
    copyNewBtn.addEventListener('click', () => {
      if (state.lastSubmittedTask && state.lastSubmittedTask.id) {
        copyText(state.lastSubmittedTask.id, '已复制新任务 ID');
      }
    });
  }

  function activateHistoryTab() {
    if (!state.panelEl) return;
    if (typeof global.switchV1Tab === 'function') {
      global.switchV1Tab('history');
    } else if (state.tabEl) {
      document.querySelectorAll('.v1-tab').forEach((b) => {
        const cur = b === state.tabEl;
        b.classList.toggle('active', cur);
        b.setAttribute('aria-selected', cur ? 'true' : 'false');
      });
      document.querySelectorAll('.v1-panel').forEach((p) => p.classList.remove('active'));
    }
    state.panelEl.classList.add('active');
    showListView();
    loadPage(true);
  }

  function bindGlobalEscOnce() {
    if (state._escBound || typeof document === 'undefined') return;
    state._escBound = true;
    document.addEventListener(
      'keydown',
      (ev) => {
        if (ev.key !== 'Escape') return;
        if (state.retryOverlayEl && state.retryOverlayEl.classList.contains('show')) {
          ev.preventDefault();
          ev.stopImmediatePropagation();
          closeRetryModal();
          return;
        }
        if (state.panelEl && state.panelEl.classList.contains('active') && state.currentDetail) {
          ev.preventDefault();
          ev.stopImmediatePropagation();
          showListView();
        }
      },
      true
    );
  }

  function mount(options) {
    const opts = options || {};
    state.apiBase = String(opts.apiBase || '');
    state.onJumpLog = typeof opts.onJumpLog === 'function' ? opts.onJumpLog : null;
    state.onCloseHostModal = typeof opts.onCloseHostModal === 'function' ? opts.onCloseHostModal : null;

    if (opts.containerEl) {
      // 独立挂载模式（适合隔离测试页或自定义容器）
      const panelEl = opts.containerEl;
      panelEl.classList.add('v1-panel', 'pg-hist-panel', 'active');
      renderPanelSkeleton(panelEl);
      bindPanelEvents(panelEl);
      state.panelEl = panelEl;
      state.tabEl = null;
      state.mounted = true;
      bindGlobalEscOnce();
      if (opts.autoLoad !== false) {
        loadPage(true);
      }
      return true;
    }

    // 默认无侵入挂载到聚合网关弹窗（#v1Tabs + #v1Overlay .modal-body）
    const tabsEl = opts.tabsEl || document.getElementById('v1Tabs');
    const panelsHostEl = opts.panelsHostEl || document.querySelector('#v1Overlay .modal-body');
    if (!tabsEl || !panelsHostEl) return false;

    let tabEl = document.getElementById('v1TabHistory');
    if (!tabEl) {
      tabEl = document.createElement('button');
      tabEl.id = 'v1TabHistory';
      tabEl.className = 'v1-tab';
      tabEl.type = 'button';
      tabEl.setAttribute('role', 'tab');
      tabEl.setAttribute('aria-selected', 'false');
      tabEl.setAttribute('aria-controls', 'v1PanelHistory');
      tabEl.dataset.tab = 'history';
      tabEl.textContent = '任务历史';
      tabsEl.appendChild(tabEl);
    }

    let panelEl = document.getElementById('v1PanelHistory');
    if (!panelEl) {
      panelEl = document.createElement('div');
      panelEl.id = 'v1PanelHistory';
      panelEl.className = 'v1-panel pg-hist-panel';
      panelEl.setAttribute('role', 'tabpanel');
      panelEl.setAttribute('aria-labelledby', 'v1TabHistory');
      panelsHostEl.appendChild(panelEl);
    }

    renderPanelSkeleton(panelEl);
    bindPanelEvents(panelEl);

    if (!tabEl.dataset.pgHistBound) {
      tabEl.dataset.pgHistBound = '1';
      tabEl.addEventListener('click', activateHistoryTab);
    }

    if (!tabsEl.dataset.pgHistWatchBound) {
      tabsEl.dataset.pgHistWatchBound = '1';
      tabsEl.addEventListener('click', (ev) => {
        const btn = ev.target && ev.target.closest ? ev.target.closest('.v1-tab') : null;
        if (btn && btn.dataset.tab !== 'history') {
          closeRetryModal();
          if (state.panelEl) state.panelEl.classList.remove('active');
        }
      });
    }

    state.tabEl = tabEl;
    state.panelEl = panelEl;
    state.mounted = true;
    bindGlobalEscOnce();
    return true;
  }

  function autoMount() {
    if (typeof document === 'undefined') return;
    if (document.getElementById('v1Tabs') && document.querySelector('#v1Overlay .modal-body')) {
      mount({});
    }
  }

  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', autoMount);
    } else {
      autoMount();
    }
  }

  global.PrismGateHistory = {
    mount,
    open: activateHistoryTab,
    refresh: () => loadPage(false),
    lookupById: (taskId) => {
      if (!state.panelEl) return;
      const idInput = state.panelEl.querySelector('#pgHistIdInput');
      if (idInput) idInput.value = String(taskId || '').trim();
      state.mode = 'id';
      state.queryId = String(taskId || '').trim();
      showListView();
      return loadPage(true);
    },
    openDetail,
    jumpToLog,
    closeRetryModal,
    _helpers: {
      escHtml,
      getStatusMeta,
      formatTimestamp,
      formatDuration,
      buildHistoryQuery,
      resolveLogTabId,
    },
  };
})(typeof window !== 'undefined' ? window : globalThis);

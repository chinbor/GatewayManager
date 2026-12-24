let stateData = null;
  let lastSeq = -1;
  let mutatingCount = 0;
  let currentLogServiceId = 'flow2api';
  let collapsedGroups = {};
  try {
    collapsedGroups = JSON.parse(localStorage.getItem('gm_collapsed_groups') || '{}') || {};
  } catch (e) { collapsedGroups = {}; }

  // 状态连接监测与批量操作防误停状态
  const STATUS_POLL_MS = 3000;
  const LOG_POLL_MS = 4000;
  const STATUS_DISCONNECT_THRESHOLD = 2;
  const GOOGLE_GATEWAY_IDS = ['aistudio2api', 'gemini2api', 'flowmusic2api', 'flow2api', 'vids2api'];

  let statusFailCount = 0;
  let isStatusDisconnected = false;
  let lastStatusSuccessAt = '';
  let statusPollInFlight = false;
  let statusPollSeq = 0;
  let batchActionInFlight = false;
  let batchStopQuerySeq = 0;

  // 异常直达状态
  let lastPreflightData = null;
  let currentHomeIssues = [];
  let pendingAccountFocus = null;

  // 主表增量更新签名缓存与变更计数（便于观测空闲零重绘）
  let lastTableStructureKey = '';
  let lastGroupSignatures = new Map();
  let lastRowSignatures = new Map();
  let lastRowCellSignatures = new Map();
  let tableDomMutationCount = 0;

  // 日志抽屉按需轮询与乱序防串显状态
  let logPollTimer = null;
  let logFetchSeq = 0;
  let logFetchAbort = null;
  let logFetchInFlight = false;

  // 弹窗栈与未保存设置保护
  const modalStack = [];
  let alertSettingsSnapshot = null;
  let adminAuthSnapshot = null;
  let pendingUnsavedModalId = '';

  const ICON_SVG_SUN = '<svg class="ui-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v2"/><path d="M12 20v2"/><path d="m4.93 4.93 1.41 1.41"/><path d="m17.66 17.66 1.41 1.41"/><path d="M2 12h2"/><path d="M20 12h2"/><path d="m6.34 17.66-1.41 1.41"/><path d="m19.07 4.93-1.41 1.41"/></svg>';
  const ICON_SVG_MOON = '<svg class="ui-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>';
  const ICON_SVG_RESTART = '<svg class="ui-icon ui-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 12a9 9 0 1 1-2.64-6.36"/><polyline points="21 3 21 9 15 9"/></svg>';
  const ICON_SVG_STOP = '<svg class="ui-icon ui-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="5" y="5" width="14" height="14" rx="2"/></svg>';
  const ICON_SVG_START = '<svg class="ui-icon ui-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polygon points="6 4 20 12 6 20 6 4"/></svg>';

  function syncSwitchControl(el, checked) {
    if (!el) return;
    const isOn = !!checked;
    if (el.classList) el.classList.toggle('on', isOn);
    if (typeof el.setAttribute === 'function') {
      el.setAttribute('aria-checked', isOn ? 'true' : 'false');
    }
  }

  function safeFocus(el) {
    if (el && typeof el.focus === 'function' && !el.disabled) {
      try { el.focus(); } catch (_) {}
    }
  }

  function isElementVisibleForFocus(el) {
    if (!el || el.disabled || el.hidden) return false;
    if (typeof el.getAttribute === 'function' && el.getAttribute('aria-hidden') === 'true') return false;
    if (typeof el.closest === 'function') {
      const hiddenAncestor = el.closest('[hidden], .v1-panel:not(.active)');
      if (hiddenAncestor) return false;
    }
    if (typeof window !== 'undefined' && typeof window.getComputedStyle === 'function') {
      try {
        const st = window.getComputedStyle(el);
        if (st && (st.display === 'none' || st.visibility === 'hidden')) return false;
      } catch (_) {}
    }
    if (typeof el.offsetParent !== 'undefined' && el.offsetParent === null) {
      if (typeof window !== 'undefined' && typeof window.getComputedStyle === 'function') {
        try {
          const st = window.getComputedStyle(el);
          if (!st || st.position !== 'fixed') return false;
        } catch (_) {
          return false;
        }
      }
    }
    return true;
  }

  function getFocusableElements(container) {
    if (!container || typeof container.querySelectorAll !== 'function') return [];
    const selector = 'button:not([disabled]), [href], input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';
    const raw = Array.from(container.querySelectorAll(selector));
    return raw.filter(isElementVisibleForFocus);
  }

  function getTopModalEntry() {
    return modalStack.length > 0 ? modalStack[modalStack.length - 1] : null;
  }

  function isModalOpen(id) {
    const el = document.getElementById(id);
    return !!(el && el.classList && el.classList.contains('show'));
  }

  function openModalDialog(id, opts = {}) {
    const ov = document.getElementById(id);
    if (!ov) return;

    const existingIdx = modalStack.findIndex((item) => item.id === id);
    let openerEl = opts.openerEl || null;
    if (!openerEl && typeof document !== 'undefined' && document.activeElement) {
      const active = document.activeElement;
      if (typeof ov.contains !== 'function' || !ov.contains(active)) {
        openerEl = active;
      }
    }
    if (existingIdx >= 0) {
      if (!openerEl) openerEl = modalStack[existingIdx].openerEl || null;
      modalStack.splice(existingIdx, 1);
    }

    const entry = {
      id,
      openerEl,
      onClose: typeof opts.onClose === 'function' ? opts.onClose : null,
    };
    modalStack.push(entry);

    if (ov.style) {
      ov.style.zIndex = String(100 + modalStack.length * 15);
    }
    ov.classList.add('show');

    const applyInitialFocus = () => {
      if (!isModalOpen(id)) return;
      let target = null;
      if (opts.initialFocus) {
        if (typeof opts.initialFocus === 'string') {
          target = document.getElementById(opts.initialFocus) || (typeof ov.querySelector === 'function' ? ov.querySelector(opts.initialFocus) : null);
        } else if (typeof opts.initialFocus === 'function') {
          target = opts.initialFocus(ov);
        } else {
          target = opts.initialFocus;
        }
      }
      if (!target && opts.focusFirstField && typeof ov.querySelector === 'function') {
        const fields = getFocusableElements(ov).filter((el) => /^(INPUT|SELECT|TEXTAREA)$/.test(String(el.tagName || '').toUpperCase()));
        if (fields.length > 0) target = fields[0];
      }
      if (!target && typeof ov.querySelector === 'function') {
        target = ov.querySelector('.modal-title[tabindex="-1"]') || getFocusableElements(ov)[0] || null;
      }
      safeFocus(target);
    };

    if (typeof queueMicrotask === 'function') {
      queueMicrotask(applyInitialFocus);
    } else {
      applyInitialFocus();
    }
  }

  function removeModalFromStack(id, opts = {}) {
    const idx = modalStack.findIndex((item) => item.id === id);
    let entry = null;
    if (idx >= 0) {
      entry = modalStack.splice(idx, 1)[0];
    }
    const ov = document.getElementById(id);
    if (ov) {
      ov.classList.remove('show');
      if (ov.style) ov.style.zIndex = '';
    }
    if (!opts.skipRestoreFocus) {
      const opener = entry && entry.openerEl;
      if (opener && isElementVisibleForFocus(opener) && (!opener.ownerDocument || opener.isConnected !== false)) {
        safeFocus(opener);
      } else {
        const top = getTopModalEntry();
        if (top) {
          const topOv = document.getElementById(top.id);
          const fallback = topOv && typeof topOv.querySelector === 'function'
            ? (topOv.querySelector('.modal-title[tabindex="-1"]') || getFocusableElements(topOv)[0])
            : null;
          safeFocus(fallback);
        }
      }
    }
  }

  function getAlertSettingsFormState() {
    const proxyEl = document.getElementById('cfgProxyUrl');
    const notifyEl = document.getElementById('cfgNotifyEnabled');
    const lowEl = document.getElementById('cfgLowCreditWarn');
    const cookieEl = document.getElementById('cfgCookieExpireDays');
    const idleEl = document.getElementById('cfgColabIdleStop');
    return {
      proxy_url: proxyEl ? String(proxyEl.value || '').trim() : '',
      notify_enabled: notifyEl ? !!notifyEl.checked : true,
      low_credit_warn: lowEl ? String(lowEl.value ?? '').trim() : '',
      cookie_expire_warn_days: cookieEl ? String(cookieEl.value ?? '').trim() : '',
      colab_idle_stop_minutes: idleEl ? String(idleEl.value ?? '').trim() : '',
    };
  }

  function isAlertSettingsDirty() {
    if (!alertSettingsSnapshot) return false;
    const cur = getAlertSettingsFormState();
    return Object.keys(alertSettingsSnapshot).some((k) => cur[k] !== alertSettingsSnapshot[k]);
  }

  function getAdminAuthFormState() {
    const uEl = document.getElementById('aaUsername');
    const pEl = document.getElementById('aaPassword');
    const lEl = document.getElementById('aaLocalNoAuth');
    const aEl = document.getElementById('aaAutoLogin');
    const mEl = document.getElementById('aaMuseKey');
    return {
      username: uEl ? String(uEl.value || '').trim() : '',
      password: pEl ? String(pEl.value || '') : '',
      local_no_auth: lEl ? !!lEl.checked : false,
      auto_login_enabled: aEl ? !!aEl.checked : false,
      muse_key: mEl ? String(mEl.value || '') : '',
      grok_current_password: document.getElementById('aaGrokCurrent')?.value || '',
    };
  }

  function isAdminAuthDirty() {
    if (!adminAuthSnapshot) return false;
    const cur = getAdminAuthFormState();
    return Object.keys(adminAuthSnapshot).some((k) => cur[k] !== adminAuthSnapshot[k]);
  }

  function discardUnsavedModalChanges() {
    const targetId = pendingUnsavedModalId;
    pendingUnsavedModalId = '';
    if (targetId === 'alertSettingsModal') alertSettingsSnapshot = null;
    if (targetId === 'adminAuthModal') adminAuthSnapshot = null;
    closeModal('unsavedConfirmModal', { force: true, skipRestoreFocus: true });
    if (targetId) closeModal(targetId, { force: true });
  }

  async function saveAndCloseUnsavedModal() {
    const targetId = pendingUnsavedModalId;
    pendingUnsavedModalId = '';
    closeModal('unsavedConfirmModal', { force: true, skipRestoreFocus: true });
    if (targetId === 'alertSettingsModal') {
      await saveAlertSettings();
    } else if (targetId === 'adminAuthModal') {
      await saveAdminAuth();
      closeModal('adminAuthModal', { force: true });
    }
  }

  function toggleGroupCollapse(groupKey) {
    collapsedGroups[groupKey] = !collapsedGroups[groupKey];
    try { localStorage.setItem('gm_collapsed_groups', JSON.stringify(collapsedGroups)); } catch (e) {}
    if (stateData) applyState(stateData, true);
  }

  function formatClockNow() {
    const now = new Date();
    const pad = (n) => String(n).padStart(2, '0');
    return `${pad(now.getHours())}:${pad(now.getMinutes())}:${pad(now.getSeconds())}`;
  }

  function updateConnectionUi() {
    const banner = document.getElementById('connectionBanner');
    const textEl = document.getElementById('connectionBannerText');
    if (banner) {
      banner.hidden = !isStatusDisconnected;
    }
    if (textEl) {
      const ts = lastStatusSuccessAt || '尚未同步';
      textEl.textContent = `连接中断 · 最后更新于 ${ts}`;
    }

    const disableBatch = isStatusDisconnected || batchActionInFlight;
    const batchBtn = document.getElementById('btnBatchToggle');
    if (batchBtn) batchBtn.disabled = disableBatch;
    const swAll = document.getElementById('swAllAutostart');
    if (swAll) swAll.disabled = disableBatch;
    const btnInspect = document.getElementById('btnInspect');
    if (btnInspect && isStatusDisconnected) btnInspect.disabled = true;
    else if (btnInspect && !isStatusDisconnected && btnInspect.textContent !== '巡检中...') btnInspect.disabled = false;
    const btnSweep = document.getElementById('btnHealthSweep');
    if (btnSweep) btnSweep.disabled = isStatusDisconnected;
  }

  function classifyServiceRuntimeState(s) {
    if (!s) return { kind: 'unknown', label: '状态未知', dot: 'dot-off', cls: 'unknown' };
    if (s.pending) {
      return { kind: 'pending', label: String(s.pending), dot: 'dot-warn', cls: 'warn' };
    }
    if (s.running) {
      return { kind: 'running', label: '运行中', dot: 'dot-on', cls: 'ok' };
    }
    if (s.user_stopped === true) {
      return { kind: 'user_stopped', label: '人工停用', dot: 'dot-off', cls: 'off' };
    }
    if (s.user_stopped === false) {
      return { kind: 'fault', label: '异常离线', dot: 'dot-err', cls: 'err' };
    }
    return { kind: 'unknown', label: '状态未知', dot: 'dot-off', cls: 'unknown' };
  }

  function extractEmailFromText(text) {
    const m = String(text || '').match(/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/);
    return m ? m[0] : '';
  }

  function collectHomeIssues(statusData, preflightData) {
    const issues = [];
    const pfChecks = (preflightData && Array.isArray(preflightData.checks)) ? preflightData.checks : [];
    const proxyCheck = pfChecks.find((c) => c && c.id === 'proxy' && (c.status === 'warn' || c.status === 'error'));
    if (proxyCheck) {
      issues.push({
        id: 'proxy',
        type: 'proxy',
        severity: proxyCheck.status === 'error' ? 'err' : 'warn',
        title: '本地代理异常',
        detail: proxyCheck.detail || '当前配置的本地代理不可达',
        actionLabel: '设置代理',
      });
    } else if (statusData && (statusData.proxy_status === 'warn' || statusData.proxy_status === 'error')) {
      issues.push({
        id: 'proxy',
        type: 'proxy',
        severity: statusData.proxy_status === 'error' ? 'err' : 'warn',
        title: '本地代理异常',
        detail: statusData.proxy_detail || '当前配置的本地代理不可达',
        actionLabel: '设置代理',
      });
    }

    const svcs = (statusData && Array.isArray(statusData.services)) ? statusData.services : [];
    for (const s of svcs) {
      if (!s) continue;
      const rtState = classifyServiceRuntimeState(s);
      if (rtState.kind === 'fault') {
        issues.push({
          id: `down:${s.id}`,
          type: 'service_down',
          severity: 'err',
          serviceId: s.id,
          serviceName: s.name || s.id,
          title: `${s.name || s.id} 异常离线`,
          detail: '服务已停止且非人工停用，可定位启动或查看日志',
          actionLabel: '去启动',
          secondaryLabel: '日志',
        });
      }

      // 人工停用或未知离线不将账号误报为凭据故障
      if (rtState.kind === 'user_stopped' || rtState.kind === 'unknown') continue;
      const acc = s.account || {};
      if (acc.state === 'err' || acc.state === 'warn') {
        const isGoogle = GOOGLE_GATEWAY_IDS.includes(s.id);
        const email = acc.email || acc.expired_email || extractEmailFromText(`${acc.summary || ''} ${acc.detail || ''}`);
        issues.push({
          id: `cred:${s.id}`,
          type: 'credential',
          severity: acc.state === 'err' ? 'err' : 'warn',
          serviceId: s.id,
          serviceName: s.name || s.id,
          email,
          isGoogle,
          title: `${s.name || s.id} 凭据异常`,
          detail: acc.summary || acc.detail || '凭据已过期或需要重新认证',
          actionLabel: isGoogle ? '处理账号' : '打开后台',
        });
      }
    }
    return issues;
  }

  function closeIssuesDropdown(restoreFocus = false) {
    const dd = document.getElementById('issuesDropdown');
    const btn = document.getElementById('btnIssuesPill');
    if (dd) dd.hidden = true;
    if (btn && typeof btn.setAttribute === 'function') {
      btn.setAttribute('aria-expanded', 'false');
    }
    if (restoreFocus) safeFocus(btn);
  }

  function toggleIssuesDropdown(ev) {
    if (ev && typeof ev.stopPropagation === 'function') ev.stopPropagation();
    const dd = document.getElementById('issuesDropdown');
    const btn = document.getElementById('btnIssuesPill');
    if (!dd || !btn) return;
    const willOpen = !!dd.hidden;
    closeOpsMenu();
    dd.hidden = !willOpen;
    if (typeof btn.setAttribute === 'function') {
      btn.setAttribute('aria-expanded', willOpen ? 'true' : 'false');
    }
    if (willOpen) {
      const firstBtn = typeof dd.querySelector === 'function' ? dd.querySelector('button:not([disabled])') : null;
      safeFocus(firstBtn);
    }
  }

  function renderIssuesUi() {
    currentHomeIssues = collectHomeIssues(stateData, lastPreflightData);
    const pill = document.getElementById('btnIssuesPill');
    const pillText = document.getElementById('btnIssuesPillText');
    const dd = document.getElementById('issuesDropdown');
    const listEl = document.getElementById('issuesList');
    if (!pill) return;

    if (currentHomeIssues.length === 0) {
      pill.hidden = true;
      closeIssuesDropdown(false);
      if (listEl) listEl.innerHTML = '';
      return;
    }

    pill.hidden = false;
    if (pillText) pillText.textContent = `需处理 ${currentHomeIssues.length} 项`;
    else pill.textContent = `需处理 ${currentHomeIssues.length} 项`;

    if (listEl) {
      listEl.innerHTML = currentHomeIssues.map((it) => {
        const dotCls = it.severity === 'err' ? 'dot-err' : 'dot-warn';
        const safeId = escapeHtml(it.id);
        const secondaryHtml = it.type === 'service_down'
          ? `<button class="btn btn-sm" type="button" data-issue-log="${escapeHtml(it.serviceId)}" onclick="handleHomeIssueLog('${escapeHtml(it.serviceId)}')">${escapeHtml(it.secondaryLabel || '日志')}</button>`
          : '';
        return `
          <div class="issue-item" data-issue-id="${safeId}" data-issue-type="${escapeHtml(it.type)}">
            <button class="issue-item-main" type="button" onclick="handleHomeIssueAction('${safeId}')">
              <span class="issue-item-title"><span class="dot ${dotCls}"></span>${escapeHtml(it.title)}</span>
              <span class="issue-item-detail">${escapeHtml(it.detail)}</span>
            </button>
            <div class="issue-item-actions">
              <button class="btn btn-sm" type="button" onclick="handleHomeIssueAction('${safeId}')">${escapeHtml(it.actionLabel)}</button>
              ${secondaryHtml}
            </div>
          </div>
        `;
      }).join('');
    }
    if (dd && !dd.hidden && currentHomeIssues.length === 0) {
      closeIssuesDropdown(false);
    }
  }

  function findGroupKeyForService(serviceId) {
    if (GOOGLE_GATEWAY_IDS.includes(serviceId)) return 'gemini';
    if (serviceId === 'muse2api') return 'muse';
    if (serviceId === 'grok2api') return 'grok';
    return '';
  }

  function highlightServiceRow(serviceId) {
    const gKey = findGroupKeyForService(serviceId);
    if (gKey && collapsedGroups[gKey]) {
      collapsedGroups[gKey] = false;
      try { localStorage.setItem('gm_collapsed_groups', JSON.stringify(collapsedGroups)); } catch (e) {}
      if (stateData) applyState(stateData, true);
    }
    const tbody = document.getElementById('tbody');
    if (!tbody || typeof tbody.querySelector !== 'function') return null;
    if (typeof tbody.querySelectorAll === 'function') {
      tbody.querySelectorAll('tr.row-highlight').forEach((r) => r.classList.remove('row-highlight'));
    }
    const row = tbody.querySelector(`tr[data-service-id="${serviceId}"]`);
    if (row) {
      row.classList.add('row-highlight');
      if (typeof row.scrollIntoView === 'function') {
        try { row.scrollIntoView({ block: 'nearest', behavior: 'smooth' }); } catch (_) {}
      }
      clearTimeout(window._rowHighlightTimer);
      window._rowHighlightTimer = setTimeout(() => {
        if (row && row.classList) row.classList.remove('row-highlight');
      }, 3600);
    }
    return row;
  }

  function focusServiceRow(serviceId, preferredControl = 'start') {
    const row = highlightServiceRow(serviceId);
    if (!row || typeof row.querySelector !== 'function') return;
    let target = null;
    if (preferredControl === 'start') {
      target = row.querySelector(`[data-focus-key="power-start:${serviceId}"]`)
        || row.querySelector(`[data-focus-key="log:${serviceId}"]`);
    } else if (preferredControl === 'admin') {
      target = row.querySelector(`[data-focus-key="admin:${serviceId}"]`);
    } else if (preferredControl === 'log') {
      target = row.querySelector(`[data-focus-key="log:${serviceId}"]`);
    }
    safeFocus(target);
  }

  function handleHomeIssueAction(issueId) {
    const issue = currentHomeIssues.find((x) => x.id === issueId);
    if (!issue) return;
    closeIssuesDropdown(false);

    if (issue.type === 'proxy') {
      openAlertSettingsModal({ focusProxy: true });
      return;
    }
    if (issue.type === 'service_down') {
      focusServiceRow(issue.serviceId, 'start');
      return;
    }
    if (issue.type === 'credential') {
      highlightServiceRow(issue.serviceId);
      if (issue.isGoogle) {
        openAccountSyncModal({ focusServiceId: issue.serviceId, focusEmail: issue.email || '' });
      } else {
        focusServiceRow(issue.serviceId, 'admin');
      }
    }
  }

  function handleHomeIssueLog(serviceId) {
    closeIssuesDropdown(false);
    highlightServiceRow(serviceId);
    selectLogTab(serviceId, true);
  }

  // 测试台状态
  let currentTestServiceId = '';
  let allModels = [];
  let modelCounts = { all: 0, text: 0, image: 0, video: 0, music: 0, audio: 0 };
  let currentCategory = 'all';
  let refImagesDataUrls = [];

  function toast(msg, ok) {
    const el = document.getElementById('toast');
    if (!el) return;
    el.textContent = msg;
    el.classList.add('show');
    el.classList.toggle('toast-err', ok === false);
    clearTimeout(window._toastTimer);
    window._toastTimer = setTimeout(() => { el.classList.remove('show'); el.classList.remove('toast-err'); }, 4200);
  }

  async function postJson(url, data) {
    const r = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data || {})
    });
    return await r.json();
  }

  const GW_CAP_DESC = {
    aistudio2api: '免积分 · 文/图/视频/音乐/TTS',
    gemini2api: '免积分 · 文/深研/图/视频/音乐',
    flowmusic2api: '耗积分 · Lyria 音乐',
    flow2api: '耗积分 · 高阶生图/视频/续写',
    vids2api: '免打码 · 3~15s视频/生图/TTS',
    muse2api: '免积分 · 文/图/视频主力',
    grok2api: '独立账号 · Web / Build',
  };

  function buildServiceStatusCellHtml(s) {
    const rt = classifyServiceRuntimeState(s);
    const wdTag = s.watchdog_restarts ? ` · 自愈${s.watchdog_restarts}` : '';
    if (rt.kind === 'pending') {
      return `<span class="status-inline warn"><span class="dot dot-warn"></span>${escapeHtml(rt.label)}</span>`;
    }
    if (rt.kind === 'running') {
      return `<span class="status-inline ok"><span class="dot dot-on"></span>运行中<span class="status-sub">· ${escapeHtml(s.mem_mb ?? 0)}M${escapeHtml(wdTag)}</span></span>`;
    }
    return `<span class="status-inline ${rt.cls}" data-runtime-kind="${rt.kind}"><span class="dot ${rt.dot}"></span>${escapeHtml(rt.label)}${escapeHtml(wdTag)}</span>`;
  }

  function buildServiceAccountCellHtml(s) {
    const acc = s.account || {};
    const st = acc.state || 'unknown';
    const accDot = st === 'ok' ? 'dot-on' : (st === 'warn' ? 'dot-warn' : (st === 'err' ? 'dot-err' : 'dot-off'));
    const accCls = st === 'warn' ? 'warn' : (st === 'err' ? 'err' : (st === 'unknown' ? 'unknown' : ''));
    const accTitle = escapeHtml([acc.summary || '', acc.detail || ''].filter(Boolean).join('\n'));
    const accText = acc.summary || (st === 'unknown' ? '未知' : '-');
    return `<span class="acc-text ${accCls}" title="${accTitle}"><span class="dot ${accDot}"></span>${escapeHtml(accText)}</span>`;
  }

  function buildServicePowerButtonsHtml(s) {
    const sid = escapeHtml(s.id);
    const sname = escapeHtml(s.name || s.id);
    if (s.running) {
      return `<button class="btn btn-sm btn-icon" type="button" data-focus-key="power-restart:${sid}" onclick="ctrlService('${sid}', 'restart')" aria-label="重启 ${sname}" title="重启 ${sname}">${ICON_SVG_RESTART}</button><button class="btn btn-sm btn-icon danger btn-power-stop" type="button" data-focus-key="power-stop:${sid}" onclick="ctrlService('${sid}', 'stop')" aria-label="停止 ${sname}" title="停止 ${sname}">${ICON_SVG_STOP}</button>`;
    }
    return `<button class="btn btn-sm btn-icon" type="button" data-focus-key="power-start:${sid}" onclick="ctrlService('${sid}', 'start')" aria-label="启动 ${sname}" title="启动 ${sname}">${ICON_SVG_START}</button>`;
  }

  function buildServiceRowInnerHtml(s) {
    const sid = escapeHtml(s.id);
    const sname = escapeHtml(s.name || s.id);
    const jsName = JSON.stringify(s.name || s.id).replace(/"/g, '&quot;');
    const jsAdminUrl = JSON.stringify(s.admin_url || '').replace(/"/g, '&quot;');
    const capText = GW_CAP_DESC[s.id] || s.desc || '';
    const isAuto = !!s.autostart;
    return `
      <td class="cell-svc">
        <div class="svc-title-row">
          <span class="svc-name">${sname}</span>
          <span class="svc-port-chip" title="${s.pid ? 'PID #' + escapeHtml(s.pid) : '未运行'}">:${escapeHtml(s.port)}</span>
        </div>
        <div class="svc-desc">${escapeHtml(capText)}</div>
      </td>
      <td class="cell-status">${buildServiceStatusCellHtml(s)}</td>
      <td class="cell-account">${buildServiceAccountCellHtml(s)}</td>
      <td class="cell-autostart">
        <button type="button" class="switch ${isAuto ? 'on' : ''}" role="switch" aria-checked="${isAuto ? 'true' : 'false'}" aria-label="${sname} 随管家自动启动" data-focus-key="autostart:${sid}" data-autostart-id="${sid}" onclick="toggleAutostart('${sid}')"></button>
      </td>
      <td class="cell-actions" style="text-align:right;">
        <div class="row-actions">
          <span class="row-actions-daily">
            <button class="btn btn-sm" type="button" data-focus-key="test:${sid}" onclick="openTestModal('${sid}', ${jsName})">测试</button>
            <button class="btn btn-sm" type="button" data-focus-key="admin:${sid}" onclick="openUrl(${jsAdminUrl})">后台</button>
            <button class="btn btn-sm" type="button" data-focus-key="log:${sid}" onclick="selectLogTab('${sid}', true)">日志</button>
          </span>
          <span class="row-actions-power" data-power-for="${sid}">
            ${buildServicePowerButtonsHtml(s)}
          </span>
        </div>
      </td>
    `;
  }

  function buildColabRowInnerHtml(colab) {
    const cState = colab.state || 'off';
    const cDot = cState === 'ok' ? 'dot-on' : (cState === 'warn' ? 'dot-warn' : 'dot-off');
    const runHtml = !colab.installed
      ? `<span class="status-inline off"><span class="dot dot-off"></span>未安装</span>`
      : (colab.active_sessions > 0
          ? `<span class="status-inline ok"><span class="dot dot-on"></span>${escapeHtml(colab.active_sessions)} 个 GPU 会话</span>`
          : `<span class="status-inline off"><span class="dot dot-off"></span>空闲<span class="status-sub">· 0 消耗</span></span>`);
    const cTitle = escapeHtml([colab.summary || '', colab.detail || ''].filter(Boolean).join('\n'));
    return `
      <td class="cell-svc">
        <div class="svc-title-row">
          <span class="svc-name">Google Colab</span>
          <span class="svc-port-chip">CLI</span>
        </div>
        <div class="svc-desc">按需云端 CPU / T4 / A100 开源算力（13 个模型）</div>
      </td>
      <td class="cell-status">${runHtml}</td>
      <td class="cell-account">
        <span class="acc-text ${cState === 'warn' ? 'warn' : ''}" title="${cTitle}">
          <span class="dot ${cDot}"></span>${escapeHtml(colab.summary || '未授权')}
        </span>
      </td>
      <td class="cell-autostart"><span class="autostart-static">按需</span></td>
      <td class="cell-actions" style="text-align:right;">
        <div class="row-actions">
          <span class="row-actions-daily">
            ${!colab.installed
              ? `<button class="btn btn-sm" type="button" data-focus-key="colab:install" onclick="installColabCli(this)">安装 CLI</button>`
              : (colab.authenticated
                  ? `<button class="btn btn-sm" type="button" data-focus-key="colab:refresh" onclick="refreshColabQuick()">刷新</button>`
                  : `<button class="btn btn-sm" type="button" data-focus-key="colab:auth" onclick="triggerColabLogin()">授权</button>`)
            }
            <button class="btn btn-sm" type="button" data-focus-key="colab:modal" onclick="openColabModal()">算力台</button>
          </span>
          ${colab.active_sessions > 0
            ? `<span class="row-actions-power"><button class="btn btn-sm btn-danger" type="button" data-focus-key="colab:release" aria-label="释放 Colab 活跃 GPU 会话" onclick="stopAllColabSessions()">释放会话</button></span>`
            : ''}
        </div>
      </td>
    `;
  }

  function renderServicesTable(d, forceRender = false) {
    const tbody = document.getElementById('tbody');
    if (!tbody) return;

    const svcs = d.services || [];
    const colab = d.colab || {};
    const svcMap = Object.fromEntries(svcs.map((s) => [s.id, s]));

    const SERVICE_GROUPS = [
      {
        key: 'gemini',
        title: 'Google 生态',
        subtitle: 'AIStudio / Gemini / FlowMusic / Flow / Vids / Colab',
        ids: ['aistudio2api', 'gemini2api', 'flowmusic2api', 'flow2api', 'vids2api'],
        includeColab: true,
      },
      {
        key: 'muse',
        title: 'Muse AI',
        subtitle: '独立账号与密钥',
        ids: ['muse2api'],
        includeColab: false,
      },
      {
        key: 'grok',
        title: 'Grok',
        subtitle: '独立账号 · Web 与 Build 成对托管',
        ids: ['grok2api'],
        includeColab: false,
      },
    ];

    const visibleGroups = [];
    for (const g of SERVICE_GROUPS) {
      const groupSvcs = g.ids.map((id) => svcMap[id]).filter(Boolean);
      if (!groupSvcs.length && !g.includeColab) continue;
      visibleGroups.push({
        ...g,
        svcs: groupSvcs,
        collapsed: !!collapsedGroups[g.key],
        runCnt: groupSvcs.filter((s) => s.running).length,
      });
    }

    const structureKey = visibleGroups
      .map((g) => `${g.key}:${g.collapsed ? '0' : '1'}:${g.svcs.map((s) => s.id).join(',')}:${g.includeColab ? 'c' : ''}`)
      .join('|');

    const nextGroupSigs = new Map();
    const nextRowSigs = new Map();
    const nextCellSigs = new Map();

    for (const g of visibleGroups) {
      nextGroupSigs.set(g.key, `${g.collapsed ? '0' : '1'}|${g.runCnt}/${g.svcs.length}`);
      if (!g.collapsed) {
        for (const s of g.svcs) {
          const acc = s.account || {};
          const rt = classifyServiceRuntimeState(s);
          const svcCellSig = `${s.name}|${s.port}|${s.pid || ''}|${GW_CAP_DESC[s.id] || s.desc || ''}`;
          const statusCellSig = `${rt.kind}|${rt.label}|${s.mem_mb ?? 0}|${s.watchdog_restarts || 0}`;
          const accountCellSig = `${acc.state || 'unknown'}|${acc.summary || ''}|${acc.detail || ''}`;
          const autostartCellSig = s.autostart ? '1' : '0';
          const powerCellSig = s.running ? '1' : '0';
          const rowKey = `svc:${s.id}`;
          nextCellSigs.set(rowKey, {
            svc: svcCellSig,
            status: statusCellSig,
            account: accountCellSig,
            autostart: autostartCellSig,
            power: powerCellSig,
            admin_url: s.admin_url || '',
          });
          nextRowSigs.set(rowKey, `${svcCellSig}#${statusCellSig}#${accountCellSig}#${autostartCellSig}#${powerCellSig}#${s.admin_url || ''}`);
        }
        if (g.includeColab) {
          const colabSig = `${colab.installed ? '1' : '0'}|${colab.authenticated ? '1' : '0'}|${colab.active_sessions || 0}|${colab.state || ''}|${colab.summary || ''}|${colab.detail || ''}`;
          nextRowSigs.set('colab', colabSig);
        }
      }
    }

    const structureUnchanged = !forceRender && structureKey === lastTableStructureKey;
    if (structureUnchanged) {
      let anyChanged = false;
      for (const [k, sig] of nextGroupSigs) {
        if (lastGroupSignatures.get(k) !== sig) { anyChanged = true; break; }
      }
      if (!anyChanged) {
        for (const [k, sig] of nextRowSigs) {
          if (lastRowSignatures.get(k) !== sig) { anyChanged = true; break; }
        }
      }
      if (!anyChanged) {
        // 数据完全无变化：跳过全部 DOM 写入
        return;
      }

      // 结构不变且具备真实 DOM 查询能力时，按分组/服务 ID 就地增量更新受影响行与单元格
      if (typeof tbody.querySelector === 'function') {
        let patchedAll = true;
        for (const g of visibleGroups) {
          const gSig = nextGroupSigs.get(g.key);
          if (lastGroupSignatures.get(g.key) !== gSig) {
            const gRow = tbody.querySelector(`tr[data-group-row="${g.key}"]`);
            if (!gRow) { patchedAll = false; break; }
            const cntEl = gRow.querySelector('.group-count');
            if (cntEl) cntEl.textContent = `${g.runCnt}/${g.svcs.length} 在线`;
          }
          if (g.collapsed) continue;
          for (const s of g.svcs) {
            const rowKey = `svc:${s.id}`;
            if (lastRowSignatures.get(rowKey) === nextRowSigs.get(rowKey)) continue;
            const tr = tbody.querySelector(`tr[data-service-id="${s.id}"]`);
            if (!tr) { patchedAll = false; break; }
            const prevCells = lastRowCellSignatures.get(rowKey) || {};
            const curCells = nextCellSigs.get(rowKey);

            if (prevCells.svc !== curCells.svc) {
              const portEl = tr.querySelector('.svc-port-chip');
              if (portEl) {
                portEl.textContent = `:${s.port}`;
                portEl.title = s.pid ? `PID #${s.pid}` : '未运行';
              }
            }
            if (prevCells.status !== curCells.status) {
              const tdStatus = tr.querySelector('.cell-status');
              if (tdStatus) tdStatus.innerHTML = buildServiceStatusCellHtml(s);
            }
            if (prevCells.account !== curCells.account) {
              const tdAcc = tr.querySelector('.cell-account');
              if (tdAcc) tdAcc.innerHTML = buildServiceAccountCellHtml(s);
            }
            if (prevCells.autostart !== curCells.autostart) {
              const swBtn = tr.querySelector('button[data-autostart-id]');
              syncSwitchControl(swBtn, !!s.autostart);
            }
            if (prevCells.power !== curCells.power) {
              const powerWrap = tr.querySelector('.row-actions-power');
              if (powerWrap) {
                const activeEl = typeof document !== 'undefined' ? document.activeElement : null;
                const hadPowerFocus = !!(activeEl && typeof powerWrap.contains === 'function' && powerWrap.contains(activeEl));
                powerWrap.innerHTML = buildServicePowerButtonsHtml(s);
                if (hadPowerFocus) {
                  const nextBtn = powerWrap.querySelector('button');
                  safeFocus(nextBtn);
                }
              }
            }
            if (prevCells.admin_url !== curCells.admin_url) {
              const adminBtn = tr.querySelector(`[data-focus-key="admin:${s.id}"]`);
              if (adminBtn) {
                adminBtn.onclick = () => openUrl(s.admin_url);
              }
            }
          }
          if (!patchedAll) break;
          if (g.includeColab && lastRowSignatures.get('colab') !== nextRowSigs.get('colab')) {
            const colabTr = tbody.querySelector('tr[data-row-id="colab"]');
            if (!colabTr) { patchedAll = false; break; }
            const activeEl = typeof document !== 'undefined' ? document.activeElement : null;
            const focusKey = (activeEl && typeof colabTr.contains === 'function' && colabTr.contains(activeEl) && activeEl.dataset)
              ? activeEl.dataset.focusKey
              : '';
            colabTr.innerHTML = buildColabRowInnerHtml(colab);
            if (focusKey) {
              safeFocus(colabTr.querySelector(`[data-focus-key="${focusKey}"]`));
            }
          }
        }
        if (patchedAll) {
          lastGroupSignatures = nextGroupSigs;
          lastRowSignatures = nextRowSigs;
          lastRowCellSignatures = nextCellSigs;
          tableDomMutationCount += 1;
          return;
        }
      }
    }

    // 结构变更（首次渲染或折叠/展开分组）时先记录表格内焦点，重建后精准恢复
    let savedFocusKey = '';
    if (typeof document !== 'undefined' && document.activeElement && typeof tbody.contains === 'function' && tbody.contains(document.activeElement)) {
      const ae = document.activeElement;
      if (ae.dataset && ae.dataset.focusKey) savedFocusKey = ae.dataset.focusKey;
      else if (typeof ae.getAttribute === 'function') savedFocusKey = ae.getAttribute('data-focus-key') || '';
    }

    tbody.innerHTML = visibleGroups.map((g) => {
      const arrow = g.collapsed ? '▸' : '▾';
      const headerRow = `
        <tr class="group-row" data-group-row="${escapeHtml(g.key)}">
          <td colspan="5">
            <button type="button" class="group-toggle-btn" data-group-key="${escapeHtml(g.key)}" data-focus-key="group:${escapeHtml(g.key)}" aria-expanded="${g.collapsed ? 'false' : 'true'}" onclick="toggleGroupCollapse('${escapeHtml(g.key)}')" title="折叠或展开 ${escapeHtml(g.title)}">
              <span class="group-arrow" aria-hidden="true">${arrow}</span>
              <span class="group-title">${escapeHtml(g.title)}</span>
              <span class="group-sub">${escapeHtml(g.subtitle)}</span>
              <span class="group-count">${g.runCnt}/${g.svcs.length} 在线</span>
            </button>
          </td>
        </tr>
      `;
      if (g.collapsed) return headerRow;
      const svcRows = g.svcs.map((s) => `<tr data-row-id="svc:${escapeHtml(s.id)}" data-service-id="${escapeHtml(s.id)}">${buildServiceRowInnerHtml(s)}</tr>`).join('');
      const colabRow = g.includeColab ? `<tr data-row-id="colab">${buildColabRowInnerHtml(colab)}</tr>` : '';
      return headerRow + svcRows + colabRow;
    }).join('');

    lastTableStructureKey = structureKey;
    lastGroupSignatures = nextGroupSigs;
    lastRowSignatures = nextRowSigs;
    lastRowCellSignatures = nextCellSigs;
    tableDomMutationCount += 1;

    if (savedFocusKey && typeof tbody.querySelector === 'function') {
      safeFocus(tbody.querySelector(`[data-focus-key="${savedFocusKey}"]`));
    }
  }

  function applyState(d, forceRender = false) {
    if (!d) return;
    if (!forceRender && mutatingCount > 0) return;
    stateData = d;
    lastSeq = d.seq;

    const svcs = d.services || [];
    const totalMem = svcs.reduce((acc, s) => acc + (s.running ? (s.mem_mb || 0) : 0), 0).toFixed(1);
    const okServices = svcs.filter((s) => (s.account || {}).state === 'ok').length;

    const statPill = document.getElementById('statPill');
    if (statPill) statPill.textContent = `${d.running_count} / ${d.total_count} 运行中`;

    const batchBtn = document.getElementById('btnBatchToggle');
    if (batchBtn) {
      const allRunning = d.running_count >= d.total_count && d.total_count > 0;
      batchBtn.className = allRunning ? 'btn btn-sm btn-danger' : 'btn btn-sm btn-success';
      batchBtn.textContent = allRunning
        ? '全部停止'
        : (d.running_count === 0 ? '全部启动' : `启动全部 (${d.running_count}/${d.total_count})`);
    }
    syncSwitchControl(document.getElementById('swAllAutostart'), !!d.all_autostart);
    syncSwitchControl(document.getElementById('swMgrAutostart'), !!d.manager_autostart);
    syncSwitchControl(document.getElementById('swWatchdog'), d.watchdog_enabled !== false);

    const logBtn = document.getElementById('btnTrimLogs');
    if (logBtn) logBtn.textContent = `清理日志 (${d.total_log_mb || 0}M)`;

    const kpiMemEl = document.getElementById('kpiMem');
    if (kpiMemEl) kpiMemEl.textContent = `${totalMem} MB`;

    const obBanner = document.getElementById('onboardingBanner');
    if (obBanner && !window._onboardingForcePreview) {
      let dismissed = false;
      try { dismissed = localStorage.getItem('gm_onboarding_dismissed') === '1'; } catch (e) {}
      obBanner.style.display = (okServices === 0 && !dismissed) ? 'flex' : 'none';
    }

    const f2Acc = (svcs.find((s) => s.id === 'flow2api') || {}).account || {};
    const fmAcc = (svcs.find((s) => s.id === 'flowmusic2api') || {}).account || {};
    const colab = d.colab || {};
    const f2Pts = typeof f2Acc.credits === 'number' ? `${f2Acc.credits}` : '--';
    const fmPts = typeof fmAcc.credits === 'number' ? `${fmAcc.credits}` : '--';
    const kpiCreditsEl = document.getElementById('kpiCredits');
    if (kpiCreditsEl) kpiCreditsEl.textContent = `Flow 积分 ${f2Pts} · Music 积分 ${fmPts}`;

    const kpiColabCuEl = document.getElementById('kpiColabCu');
    if (kpiColabCuEl) {
      kpiColabCuEl.textContent = colab.total_cu_text
        ? String(colab.total_cu_text)
        : (colab.authenticated ? '0.00 CU' : '未授权');
    }

    const kpiWdEl = document.getElementById('kpiWatchdog');
    if (kpiWdEl) {
      kpiWdEl.textContent = d.watchdog_enabled !== false
        ? `已开启 · 自愈 ${d.total_watchdog_restarts || 0} 次`
        : '已关闭';
    }

    const kpiModelsEl = document.getElementById('kpiModels');
    if (kpiModelsEl) {
      kpiModelsEl.textContent = d.model_total > 0 ? `${d.model_total} 个` : '统计中...';
    }
    const kpiAliasesEl = document.getElementById('kpiAliases');
    if (kpiAliasesEl) {
      if (typeof d.model_alias_count === 'number' && Number.isFinite(d.model_alias_count)) {
        kpiAliasesEl.textContent = `${d.model_alias_count} 条`;
      } else {
        kpiAliasesEl.textContent = '—';
      }
    }

    const lastRefEl = document.getElementById('lastRefreshTime');
    if (lastRefEl) lastRefEl.textContent = `更新于 ${d.timestamp || ''}`;

    renderServicesTable(d, forceRender);
    renderIssuesUi();
    updateConnectionUi();
  }

  async function pollStatus(opts = {}) {
    const manual = !!opts.manual;
    if (!manual) {
      if (mutatingCount > 0 || statusPollInFlight) return;
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
    }
    const reqSeq = ++statusPollSeq;
    statusPollInFlight = true;
    try {
      const r = await fetch('/api/status');
      if (!r || !r.ok) {
        throw new Error(`HTTP ${r ? r.status : 'network'}`);
      }
      const d = await r.json();
      if (!d || typeof d !== 'object') {
        throw new Error('invalid status payload');
      }
      if (reqSeq !== statusPollSeq) return;
      statusFailCount = 0;
      const wasDisconnected = isStatusDisconnected;
      isStatusDisconnected = false;
      lastStatusSuccessAt = d.timestamp || formatClockNow();
      if (mutatingCount === 0) applyState(d);
      else updateConnectionUi();
      if (wasDisconnected) toast('服务状态连接已恢复');
    } catch (e) {
      if (reqSeq !== statusPollSeq) return;
      statusFailCount += 1;
      if (statusFailCount >= STATUS_DISCONNECT_THRESHOLD) {
        isStatusDisconnected = true;
        updateConnectionUi();
      }
    } finally {
      if (reqSeq === statusPollSeq) {
        statusPollInFlight = false;
      }
    }
  }

  function isLogDrawerOpen() {
    const drawer = document.getElementById('logDrawer');
    return !!(drawer && drawer.classList && !drawer.classList.contains('collapsed'));
  }

  function stopLogPolling() {
    if (logPollTimer) {
      clearInterval(logPollTimer);
      logPollTimer = null;
    }
    logFetchSeq += 1;
    if (logFetchAbort) {
      try { logFetchAbort.abort(); } catch (_) {}
      logFetchAbort = null;
    }
    logFetchInFlight = false;
  }

  function startLogPolling() {
    if (logPollTimer) {
      clearInterval(logPollTimer);
      logPollTimer = null;
    }
    if (!isLogDrawerOpen()) return;
    logPollTimer = setInterval(() => {
      if (!isLogDrawerOpen()) {
        stopLogPolling();
        return;
      }
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
      if (logFetchInFlight) return;
      refreshEmbeddedLog({ source: 'auto' });
    }, LOG_POLL_MS);
  }

  function toggleLogDrawer(forceOpen) {
    const drawer = document.getElementById('logDrawer');
    const btn = document.getElementById('btnToggleLogDrawer');
    const titleBtn = document.getElementById('btnLogDrawerTitle');
    if (!drawer) return;
    const willOpen = typeof forceOpen === 'boolean' ? forceOpen : drawer.classList.contains('collapsed');
    drawer.classList.toggle('collapsed', !willOpen);
    if (btn) {
      btn.textContent = willOpen ? '▼ 收起' : '▲ 展开';
      if (typeof btn.setAttribute === 'function') btn.setAttribute('aria-expanded', willOpen ? 'true' : 'false');
    }
    if (titleBtn && typeof titleBtn.setAttribute === 'function') {
      titleBtn.setAttribute('aria-expanded', willOpen ? 'true' : 'false');
    }
    if (willOpen) {
      refreshEmbeddedLog({ manual: true });
      startLogPolling();
    } else {
      stopLogPolling();
    }
  }

  async function selectLogTab(id, autoOpen = false) {
    currentLogServiceId = id;
    const tabs = document.querySelectorAll('#logTabs .log-tab');
    tabs.forEach((btn) => {
      const isCur = btn.dataset.sid === id;
      btn.classList.toggle('active', isCur);
      if (typeof btn.setAttribute === 'function') btn.setAttribute('aria-selected', isCur ? 'true' : 'false');
    });
    const pre = document.getElementById('embeddedLogContent');
    if (pre) pre.textContent = `正在加载 ${id} 日志...`;

    if (autoOpen && !isLogDrawerOpen()) {
      toggleLogDrawer(true);
      return;
    }
    if (isLogDrawerOpen()) {
      await refreshEmbeddedLog({ manual: true });
    }
  }

  let rawEmbeddedLog = '';

  function renderFilteredLog() {
    const pre = document.getElementById('embeddedLogContent');
    if (!pre) return;
    const kw = (document.getElementById('logFilterInput')?.value || '').trim().toLowerCase();
    const errOnly = !!document.getElementById('logErrorsOnly')?.checked;
    const autoScroll = document.getElementById('logAutoScroll')?.checked !== false;
    const errRe = /(error|warn|warning|exception|traceback|failed|429|502|503|500|timeout|err\()/i;

    let lines = (rawEmbeddedLog || '暂无日志').split('\n');
    if (errOnly) {
      lines = lines.filter((l) => l.startsWith('===') || errRe.test(l));
    }
    if (kw) {
      lines = lines.filter((l) => l.startsWith('===') || l.toLowerCase().includes(kw));
    }
    pre.textContent = lines.length ? lines.join('\n') : '（无匹配日志行）';
    if (autoScroll) {
      pre.scrollTop = pre.scrollHeight;
    }
  }

  async function copyEmbeddedLog() {
    const pre = document.getElementById('embeddedLogContent');
    if (!pre) return;
    try {
      await navigator.clipboard.writeText(pre.textContent || '');
      toast('日志已复制');
    } catch (e) {
      toast('复制失败，请手动选中');
    }
  }

  async function refreshEmbeddedLog(opts = {}) {
    if (!isLogDrawerOpen()) return;
    const manual = !!opts.manual;
    if (!manual) {
      if (logFetchInFlight) return;
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
    }
    if (logFetchAbort) {
      try { logFetchAbort.abort(); } catch (_) {}
      logFetchAbort = null;
    }
    const reqSeq = ++logFetchSeq;
    const targetSid = currentLogServiceId;
    const controller = typeof AbortController === 'function' ? new AbortController() : null;
    logFetchAbort = controller;
    logFetchInFlight = true;
    try {
      const r = await fetch(
        `/api/logs?id=${encodeURIComponent(targetSid)}`,
        controller ? { signal: controller.signal } : undefined
      );
      if (!r || !r.ok) return;
      const d = await r.json();
      if (reqSeq !== logFetchSeq || targetSid !== currentLogServiceId || !isLogDrawerOpen()) return;
      rawEmbeddedLog = (d && d.text) || '暂无日志';
      renderFilteredLog();
    } catch (e) {
      if (e && e.name === 'AbortError') return;
    } finally {
      if (reqSeq === logFetchSeq) {
        logFetchInFlight = false;
        logFetchAbort = null;
      }
    }
  }

  async function ctrlService(id, action) {
    mutatingCount++;
    try {
      const r = await postJson('/api/action', { id, action });
      if (r.status) applyState(r.status, true);
      toast(r.message || '指令已发送');
    } finally {
      mutatingCount = Math.max(0, mutatingCount - 1);
    }
  }

  async function openBatchStopModal() {
    if (isStatusDisconnected || !stateData || batchActionInFlight || mutatingCount > 0) return;
    if (isModalOpen('batchStopModal')) {
      safeFocus(document.getElementById('btnCancelBatchStop'));
      return;
    }

    const runningSvcs = (stateData.services || []).filter((s) => s && s.running);
    const listEl = document.getElementById('batchStopServicesList');
    if (listEl) {
      if (runningSvcs.length > 0) {
        listEl.innerHTML = runningSvcs
          .map((s) => `<span class="confirm-svc-chip">${escapeHtml(s.name || s.id)} (:${escapeHtml(s.port)})</span>`)
          .join('');
      } else {
        listEl.textContent = '当前没有运行中的服务';
      }
    }

    const tasksEl = document.getElementById('batchStopActiveTasks');
    if (tasksEl) {
      tasksEl.classList.remove('is-warn');
      tasksEl.textContent = '正在查询活动任务...';
    }
    const confirmBtn = document.getElementById('btnConfirmBatchStop');
    if (confirmBtn) confirmBtn.disabled = false;

    openModalDialog('batchStopModal', { initialFocus: 'btnCancelBatchStop' });

    const qSeq = ++batchStopQuerySeq;
    try {
      const sr = await _fetchJsonChecked('/api/v1-gateway/stats');
      if (qSeq !== batchStopQuerySeq || !isModalOpen('batchStopModal')) return;
      const st = sr && sr.stats;
      if (!st || typeof st.active_tasks !== 'number' || !Number.isFinite(st.active_tasks)) {
        throw new Error('活动任务数缺失');
      }
      if (tasksEl) {
        if (st.active_tasks > 0) {
          tasksEl.classList.add('is-warn');
          tasksEl.textContent = `${st.active_tasks} 个活动任务正在进行（停止将中断任务）`;
        } else {
          tasksEl.classList.remove('is-warn');
          tasksEl.textContent = '0 个活动任务';
        }
      }
    } catch (e) {
      if (qSeq !== batchStopQuerySeq || !isModalOpen('batchStopModal')) return;
      if (tasksEl) {
        tasksEl.classList.add('is-warn');
        tasksEl.textContent = '未知（无法查询活动任务，请谨慎操作）';
      }
    }
  }

  async function confirmBatchStop() {
    if (isStatusDisconnected || batchActionInFlight || mutatingCount > 0) return;
    const confirmBtn = document.getElementById('btnConfirmBatchStop');
    if (confirmBtn) confirmBtn.disabled = true;
    closeModal('batchStopModal', { force: true });
    await batchRun('stop_all');
  }

  async function toggleAllRunning() {
    if (isStatusDisconnected) {
      toast('连接中断，已禁用批量开关，请恢复后再试', false);
      return;
    }
    if (!stateData || batchActionInFlight || mutatingCount > 0) return;
    const allRunning = stateData.running_count >= stateData.total_count && stateData.total_count > 0;
    if (allRunning) {
      await openBatchStopModal();
      return;
    }
    await batchRun('start_all');
  }

  async function batchRun(action) {
    if (isStatusDisconnected || batchActionInFlight) return;
    batchActionInFlight = true;
    mutatingCount++;
    updateConnectionUi();
    try {
      const r = await postJson('/api/batch', { action });
      if (r.status) applyState(r.status, true);
      toast(r.message || '批量指令已发送');
    } finally {
      batchActionInFlight = false;
      mutatingCount = Math.max(0, mutatingCount - 1);
      updateConnectionUi();
    }
  }

  async function toggleAutostart(id, enable) {
    mutatingCount++;
    try {
      const curItem = stateData && stateData.services ? stateData.services.find((x) => x.id === id) : null;
      const targetEnable = typeof enable === 'boolean' ? enable : !(curItem && curItem.autostart);
      if (curItem) {
        curItem.autostart = targetEnable;
        stateData.all_autostart = stateData.services.every((x) => x.autostart);
        applyState(stateData, false);
      }
      const r = await postJson('/api/autostart', { id, enable: targetEnable });
      if (r.status) applyState(r.status, false);
      toast(r.message || '自启状态已更新');
    } finally {
      mutatingCount = Math.max(0, mutatingCount - 1);
    }
  }

  async function toggleAllAutostart() {
    if (isStatusDisconnected || batchActionInFlight) {
      toast('连接中断，暂不可批量修改自启', false);
      return;
    }
    batchActionInFlight = true;
    mutatingCount++;
    updateConnectionUi();
    try {
      const targetEnable = !(stateData && stateData.all_autostart);
      if (stateData && stateData.services) {
        stateData.all_autostart = targetEnable;
        stateData.services.forEach((s) => s.autostart = targetEnable);
        applyState(stateData, false);
      }
      const act = targetEnable ? 'enable_all_autostart' : 'disable_all_autostart';
      const r = await postJson('/api/batch', { action: act });
      if (r.status) applyState(r.status, false);
      toast(r.message || '已切换全部网关开机自启');
    } finally {
      batchActionInFlight = false;
      mutatingCount = Math.max(0, mutatingCount - 1);
      updateConnectionUi();
    }
  }

  async function toggleManagerAutostart() {
    mutatingCount++;
    try {
      const targetEnable = !(stateData && stateData.manager_autostart);
      if (stateData) {
        stateData.manager_autostart = targetEnable;
        applyState(stateData, false);
      }
      const r = await postJson('/api/autostart', { id: 'gateway_manager', enable: targetEnable });
      if (r.status) applyState(r.status, false);
      toast(r.message || '已更新管家自启状态');
    } finally {
      mutatingCount = Math.max(0, mutatingCount - 1);
    }
  }

  async function toggleWatchdog() {
    mutatingCount++;
    try {
      const targetEnable = !(stateData && stateData.watchdog_enabled !== false);
      if (stateData) {
        stateData.watchdog_enabled = targetEnable;
        applyState(stateData, false);
      }
      const r = await postJson('/api/settings', { watchdog_enabled: targetEnable });
      if (r.status) applyState(r.status, false);
      toast(targetEnable ? '已开启崩溃自愈守护 (Watchdog)' : '已关闭崩溃自愈守护');
    } finally {
      mutatingCount = Math.max(0, mutatingCount - 1);
    }
  }

  async function inspectAccounts() {
    const btn = document.getElementById('btnInspect');
    btn.disabled = true;
    btn.textContent = '巡检中...';
    try {
      const r = await postJson('/api/accounts/inspect', {});
      if (r.status) applyState(r.status, true);
      toast(r.message || '过期巡检完成');
    } finally {
      btn.disabled = false;
      btn.textContent = '过期巡检';
    }
  }

  async function trimLogs() {
    const r = await postJson('/api/logs/trim', {});
    if (r.status) applyState(r.status, true);
    toast(r.message || '日志清理完成');
    refreshEmbeddedLog();
  }

  let _sweepTimer = null;
  function _renderSweepBtn(sweep) {
    const btn = document.getElementById('btnHealthSweep');
    if (!btn || !sweep) return;
    if (sweep.running) {
      btn.textContent = `⏹ 体检 ${sweep.done}/${sweep.total}`;
      btn.classList.add('btn-primary');
    } else {
      btn.textContent = '🩺 低速体检';
      btn.classList.remove('btn-primary');
    }
  }

  async function _pollHealthSweep() {
    try {
      const r = await fetch('/api/health-sweep').then(x => x.json());
      if (r && r.sweep) {
        _renderSweepBtn(r.sweep);
        if (!r.sweep.running && _sweepTimer) {
          clearInterval(_sweepTimer);
          _sweepTimer = null;
          toast(`低速体检结束：通过 ${r.sweep.passed}/${r.sweep.total}，失败 ${r.sweep.failed}`);
          if (currentTestServiceId) loadTestModels(currentTestServiceId);
        }
      }
    } catch (_) {}
  }

  async function toggleHealthSweep() {
    const btn = document.getElementById('btnHealthSweep');
    const isRunning = btn && btn.textContent.includes('体检 ');
    if (isRunning) {
      const r = await postJson('/api/health-sweep/stop', {});
      _renderSweepBtn(r.sweep);
      toast(r.message || '已停止体检');
      return;
    }
    const r = await postJson('/api/health-sweep', {});
    toast(r.message || (r.ok ? '已启动体检' : '启动失败'));
    if (r.ok) {
      _renderSweepBtn(r.sweep);
      if (_sweepTimer) clearInterval(_sweepTimer);
      _sweepTimer = setInterval(_pollHealthSweep, 2500);
    }
  }

  async function checkVersions() {
    const btn = document.getElementById('btnCheckVer');
    btn.disabled = true;
    btn.textContent = '检查中...';
    try {
      const r = await postJson('/api/version/check', {});
      if (r.status) applyState(r.status, true);
      toast('远端版本检查完成');
    } finally {
      btn.disabled = false;
      btn.textContent = '检查更新';
    }
  }

  async function updateService(id) {
    toast('正在拉取 Git 更新...');
    const r = await postJson('/api/version/update', { id });
    if (r.status) applyState(r.status, true);
    toast(r.message || '更新完成');
  }

  async function alignService(id) {
    if (!confirm('对齐远端会把本地分支重置到远端最新版本（会自动先建备份分支）。仅在本地内容与远端一致时才会执行；包含真实本地修改时会被拒绝。继续？')) return;
    toast('正在对齐远端...');
    const r = await postJson('/api/version/align', { id });
    if (r.status) applyState(r.status, true);
    toast(r.message || (r.ok ? '对齐完成' : '对齐被拒绝'), r.ok);
  }

  function openUrl(url) {
    postJson('/api/open', { kind: 'url', target: url });
  }

  /* ==================== 多模态模型在线测试台 ==================== */
  const CAT_LABELS = [
    { key: 'all', label: '全部模型' },
    { key: 'text', label: '💬 文字/对话' },
    { key: 'image', label: '🎨 图片生成' },
    { key: 'video', label: '🎬 视频生成' },
    { key: 'music', label: '🎵 音乐作曲' },
    { key: 'audio', label: '🎙️ 语音 / TTS' },
  ];

  // ======================== 聚合网关（/v1）面板 ========================
  let v1Info = null;
  let v1GatewayReady = false;
  let v1KeyRevealed = false;
  let v1GatewayLoadSeq = 0;
  let v1ExampleRealCodes = [];
  let v1Models = [];
  let v1CatFilter = 'all';

  let v1TaskFilter = 'all';
  let v1MonitorTasks = [];
  let v1MonitorStats = null;
  let v1MonitorHasLoaded = false;
  let v1MonitorTimer = null;
  let v1MonitorSeq = 0;
  let v1MonitorInFlight = false;
  let v1MonitorAbort = null;
  const v1CancellingTaskIds = new Set();
  const V1_MONITOR_POLL_MS = 3000;

  const V1_CAT_LABEL = { text: '文本', image: '图片', video: '视频', music: '音乐', audio: '音频' };
  const V1_TASK_KIND_LABEL = { image: '图片', video: '视频', audio: '音频', music: '音乐', speech: '语音', tts: '语音' };

  function maskV1ApiKey(key) {
    const raw = String(key || '').trim();
    if (!raw) return '—';
    if (raw.length <= 4) return '••••••••';
    if (raw.length <= 10) return `${raw.slice(0, 2)}••••••${raw.slice(-2)}`;
    return `${raw.slice(0, 6)}••••••••${raw.slice(-4)}`;
  }

  function getV1TaskStatusMeta(status) {
    const st = String(status || '').toLowerCase();
    if (st === 'queued') return { label: '排队中', badgeClass: 'v1-badge-run', group: 'active' };
    if (st === 'processing') return { label: '处理中', badgeClass: 'v1-badge-run', group: 'active' };
    if (st === 'failed') return { label: '失败', badgeClass: 'v1-badge-err', group: 'failed' };
    if (st === 'succeeded') return { label: '已完成', badgeClass: 'v1-badge-ok', group: 'done' };
    if (st === 'cancelled') return { label: '已取消', badgeClass: 'v1-badge-muted', group: 'done' };
    return { label: status ? String(status) : '未知', badgeClass: 'v1-badge-muted', group: 'done' };
  }

  function filterV1Tasks(tasks, filterKey) {
    const list = Array.isArray(tasks) ? tasks : [];
    const key = filterKey || 'all';
    if (key === 'all') return list.slice();
    return list.filter((t) => getV1TaskStatusMeta(t && t.status).group === key);
  }

  function countV1TasksByFilter(tasks) {
    const list = Array.isArray(tasks) ? tasks : [];
    const counts = { all: list.length, active: 0, failed: 0, done: 0 };
    for (const t of list) {
      const grp = getV1TaskStatusMeta(t && t.status).group;
      if (grp === 'active') counts.active += 1;
      else if (grp === 'failed') counts.failed += 1;
      else counts.done += 1;
    }
    return counts;
  }

  function formatV1SuccessRate(stats) {
    const total = Number(stats && stats.total != null ? stats.total : 0);
    if (!Number.isFinite(total) || total <= 0) return '—';
    const rate = stats && stats.success_rate;
    if (rate === undefined || rate === null || Number.isNaN(Number(rate))) return '—';
    return `${rate}%`;
  }

  function getV1TaskDetailDisplay(task) {
    const st = String((task && task.status) || '').toLowerCase();
    const errText = String((task && task.error) || '').trim();
    const promptText = String((task && task.prompt_preview) || '').trim();
    if (st === 'failed') {
      return {
        primaryText: errText || '任务执行失败',
        secondaryText: promptText && promptText !== errText ? promptText : '',
        isError: true,
      };
    }
    if (st === 'cancelled') {
      return {
        primaryText: errText || promptText || '用户已取消',
        secondaryText: errText && promptText && promptText !== errText ? promptText : '',
        isError: false,
      };
    }
    return {
      primaryText: promptText || errText || '',
      secondaryText: '',
      isError: false,
    };
  }

  function setV1ConnectButtonsDisabled(disabled) {
    ['btnCopyV1BaseUrl', 'btnCopyV1ApiKey', 'btnToggleV1Key'].forEach((id) => {
      const el = document.getElementById(id);
      if (el) el.disabled = !!disabled;
    });
  }

  function setV1ConnectError(message) {
    const bar = document.getElementById('v1ConnectError');
    const txt = document.getElementById('v1ConnectErrorText');
    if (!bar) return;
    if (message) {
      if (txt) txt.textContent = message;
      bar.hidden = false;
    } else {
      bar.hidden = true;
    }
  }

  function setV1KeyReveal(revealed) {
    const next = Boolean(revealed) && v1GatewayReady && !!v1Info;
    v1KeyRevealed = next;
    renderV1ConnectView();
  }

  function toggleV1KeyReveal() {
    if (!v1GatewayReady || !v1Info) {
      toast('聚合网关信息未就绪', false);
      return;
    }
    setV1KeyReveal(!v1KeyRevealed);
  }

  function isV1OverlayOpen() {
    const ov = document.getElementById('v1Overlay');
    return !!(ov && ov.classList.contains('show'));
  }

  function isV1MonitorActive() {
    const panel = document.getElementById('v1PanelMonitor');
    return isV1OverlayOpen() && !!(panel && panel.classList.contains('active'));
  }

  function isV1MonitorVisible() {
    if (!isV1MonitorActive()) return false;
    if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return false;
    return true;
  }

  function stopV1MonitorPolling() {
    if (v1MonitorTimer) {
      clearInterval(v1MonitorTimer);
      v1MonitorTimer = null;
    }
    v1MonitorSeq += 1;
    if (v1MonitorAbort) {
      try { v1MonitorAbort.abort(); } catch (_) {}
      v1MonitorAbort = null;
    }
    v1MonitorInFlight = false;
  }

  function startV1MonitorPolling() {
    if (v1MonitorTimer) {
      clearInterval(v1MonitorTimer);
      v1MonitorTimer = null;
    }
    if (!isV1MonitorActive()) return;
    v1MonitorTimer = setInterval(() => {
      if (!isV1MonitorActive()) {
        stopV1MonitorPolling();
        return;
      }
      if (!isV1MonitorVisible() || v1MonitorInFlight) return;
      refreshV1Monitor({ source: 'auto' });
    }, V1_MONITOR_POLL_MS);
  }

  async function openV1Gateway() {
    v1KeyRevealed = false;
    openModalDialog('v1Overlay');
    if (isV1MonitorActive()) {
      startV1MonitorPolling();
      refreshV1Monitor({ manual: true });
    }
    await refreshV1Gateway();
  }

  function closeV1Gateway(opts = {}) {
    window.PrismGateModelDetails?.resetSensitiveState();
    v1KeyRevealed = false;
    if (v1GatewayReady && v1Info) {
      renderV1ConnectView();
    } else {
      const btn = document.getElementById('btnToggleV1Key');
      if (btn) {
        btn.setAttribute('aria-pressed', 'false');
        btn.textContent = '显示';
      }
      const keyEl = document.getElementById('v1ApiKey');
      if (keyEl) keyEl.dataset.masked = 'true';
    }
    stopV1MonitorPolling();
    removeModalFromStack('v1Overlay', opts);
  }

  function switchV1Tab(name) {
    if (v1KeyRevealed) {
      v1KeyRevealed = false;
      if (v1GatewayReady && v1Info) renderV1ConnectView();
    }
    document.querySelectorAll('.v1-tab').forEach((b) => {
      const isCur = b.dataset.tab === name;
      b.classList.toggle('active', isCur);
      b.setAttribute('aria-selected', isCur ? 'true' : 'false');
    });
    document.querySelectorAll('.v1-panel').forEach((p) => p.classList.remove('active'));
    const map = { connect: 'v1PanelConnect', endpoints: 'v1PanelEndpoints', models: 'v1PanelModels', monitor: 'v1PanelMonitor' };
    const el = document.getElementById(map[name]);
    if (el) el.classList.add('active');
    if (name === 'monitor') {
      refreshV1Monitor({ manual: true });
      startV1MonitorPolling();
    } else {
      stopV1MonitorPolling();
    }
  }

  function setV1MonitorError(message) {
    const bar = document.getElementById('v1MonitorError');
    const txt = document.getElementById('v1MonitorErrorText');
    if (!bar) return;
    if (message) {
      if (txt) txt.textContent = message;
      bar.hidden = false;
    } else {
      bar.hidden = true;
    }
  }

  function updateV1TaskFilterBar() {
    const counts = countV1TasksByFilter(v1MonitorTasks);
    const idMap = {
      all: 'v1TaskCountAll',
      active: 'v1TaskCountActive',
      failed: 'v1TaskCountFailed',
      done: 'v1TaskCountDone',
    };
    Object.keys(idMap).forEach((k) => {
      const el = document.getElementById(idMap[k]);
      if (el) el.textContent = String(counts[k] ?? 0);
    });
    document.querySelectorAll('#v1TaskFilterBar .v1-filter-btn').forEach((btn) => {
      const active = btn.dataset.filter === v1TaskFilter;
      btn.classList.toggle('active', active);
      btn.setAttribute('aria-pressed', active ? 'true' : 'false');
    });
  }

  function setV1TaskFilter(filterKey) {
    const allowed = ['all', 'active', 'failed', 'done'];
    v1TaskFilter = allowed.includes(filterKey) ? filterKey : 'all';
    updateV1TaskFilterBar();
    renderV1TaskList();
  }

  async function copyV1TaskId(taskId) {
    const fullId = String(taskId || '').trim();
    if (!fullId) {
      toast('暂无可复制的任务 ID', false);
      return;
    }
    try {
      await navigator.clipboard.writeText(fullId);
      toast(`已复制任务 ID：${fullId.slice(0, 12)}${fullId.length > 12 ? '…' : ''}`);
    } catch (e) {
      toast('复制任务 ID 失败，请手动选中', false);
    }
  }

  function renderV1TaskList() {
    const taskBox = document.getElementById('v1TaskList');
    if (!taskBox) return;
    updateV1TaskFilterBar();

    if (!v1MonitorTasks.length) {
      taskBox.innerHTML = '<div class="v1-mon-empty">暂无异步任务记录</div>';
      return;
    }

    const filtered = filterV1Tasks(v1MonitorTasks, v1TaskFilter);
    if (!filtered.length) {
      taskBox.innerHTML = '<div class="v1-mon-empty">当前筛选条件下暂无任务</div>';
      return;
    }

    taskBox.innerHTML = filtered.map((t) => {
      const fullId = String((t && t.id) || '');
      const shortId = fullId.slice(0, 8) || '—';
      const meta = getV1TaskStatusMeta(t && t.status);
      const detail = getV1TaskDetailDisplay(t);
      const canCancel = meta.group === 'active';
      const isCancelling = v1CancellingTaskIds.has(fullId);
      const kindLabel = V1_TASK_KIND_LABEL[String((t && t.kind) || '').toLowerCase()] || (t && t.kind) || '';
      const rowCls = meta.group === 'failed' ? 'v1-mon-row is-failed' : 'v1-mon-row';
      const detailHtml = detail.primaryText
        ? (detail.isError
            ? `<div class="v1-mon-error-text" title="${escapeHtml(detail.primaryText)}">错误：${escapeHtml(detail.primaryText.slice(0, 160))}</div>`
            : `<div class="v1-mon-detail" title="${escapeHtml(detail.primaryText)}">${escapeHtml(detail.primaryText.slice(0, 120))}</div>`)
        : '';
      const subHtml = detail.secondaryText
        ? `<div class="v1-mon-sub-preview" title="${escapeHtml(detail.secondaryText)}">提示词：${escapeHtml(detail.secondaryText.slice(0, 80))}</div>`
        : '';
      const idBtnHtml = fullId
        ? `<button class="v1-task-id-btn" type="button" data-task-id="${escapeHtml(fullId)}" title="点击复制完整任务 ID：${escapeHtml(fullId)}" aria-label="复制任务 ID ${escapeHtml(fullId)}" onclick="copyV1TaskId(this.dataset.taskId)">${escapeHtml(shortId)} · 复制ID</button>`
        : '';
      const cancelBtnHtml = canCancel
        ? `<button class="btn btn-sm btn-danger v1-cancel-btn" type="button" data-task-id="${escapeHtml(fullId)}" ${isCancelling ? 'disabled' : ''} onclick="cancelV1Task(this.dataset.taskId)">${isCancelling ? '取消中…' : '取消'}</button>`
        : '';
      return `
        <div class="${rowCls}" data-task-id="${escapeHtml(fullId)}" data-task-status="${escapeHtml((t && t.status) || '')}">
          <div class="v1-mon-main">
            <div class="v1-mon-meta">
              <span class="${meta.badgeClass}">${escapeHtml(meta.label)}</span>
              ${kindLabel ? `<span class="v1-badge-tag">${escapeHtml(kindLabel)}</span>` : ''}
              <strong class="v1-mon-model">${escapeHtml((t && t.service) || '')}/${escapeHtml((t && t.model) || '')}</strong>
            </div>
            ${detailHtml}
            ${subHtml}
          </div>
          <div class="v1-mon-row-actions">
            ${idBtnHtml}
            ${cancelBtnHtml}
          </div>
        </div>
      `;
    }).join('');
  }

  function renderV1RecentCalls(calls) {
    const callBox = document.getElementById('v1RecentCalls');
    if (!callBox) return;
    const list = Array.isArray(calls) ? calls : [];
    if (!list.length) {
      callBox.innerHTML = '<div class="v1-mon-empty">暂无 /v1 调用记录</div>';
      return;
    }
    callBox.innerHTML = list.map((c) => {
      const bCls = c.ok ? 'v1-badge-ok' : 'v1-badge-err';
      const statusText = c.ok ? '成功' : `失败 ${c.status ?? ''}`.trim();
      const tags = [c.stream ? '流式' : '', c.failover ? '容灾' : ''].filter(Boolean).map((x) => `<span class="v1-badge-tag">${x}</span>`).join('');
      const errHtml = c.error
        ? `<div class="v1-mon-error-text" title="${escapeHtml(c.error)}">${escapeHtml(String(c.error).slice(0, 120))}</div>`
        : '';
      return `
        <div class="${c.ok ? 'v1-mon-row' : 'v1-mon-row is-failed'}">
          <div class="v1-mon-main">
            <div class="v1-mon-meta">
              <span class="v1-mon-time">${escapeHtml(c.time || '')}</span>
              <span class="${bCls}">${escapeHtml(statusText)}</span>
              <span>${escapeHtml(c.endpoint || '')}</span>
              <strong class="v1-mon-model">${escapeHtml(c.service || '-')}/${escapeHtml(c.model || '')}</strong>
              ${tags}
            </div>
            ${errHtml}
          </div>
          <span class="v1-mon-latency">${c.elapsed_ms ?? 0}ms</span>
        </div>
      `;
    }).join('');
  }

  async function _fetchJsonChecked(url, options) {
    const res = await fetch(url, options);
    if (!res || !res.ok) {
      const code = res ? res.status : '网络异常';
      throw new Error(`HTTP ${code}`);
    }
    const data = await res.json();
    if (data && data.ok === false) {
      throw new Error(data.message || data.error || '接口返回失败');
    }
    return data;
  }

  async function refreshV1Monitor(opts = {}) {
    const source = opts.source || 'manual';
    if (source === 'auto') {
      if (!isV1MonitorVisible() || v1MonitorInFlight) return;
    } else if (v1MonitorAbort) {
      try { v1MonitorAbort.abort(); } catch (_) {}
      v1MonitorAbort = null;
    }

    const reqSeq = ++v1MonitorSeq;
    const controller = typeof AbortController === 'function' ? new AbortController() : null;
    v1MonitorAbort = controller;
    v1MonitorInFlight = true;
    const fetchOpts = controller ? { signal: controller.signal } : undefined;

    try {
      const [sr, tr] = await Promise.all([
        _fetchJsonChecked('/api/v1-gateway/stats', fetchOpts),
        _fetchJsonChecked('/api/v1-gateway/tasks?summary=1', fetchOpts),
      ]);
      if (reqSeq !== v1MonitorSeq || !isV1MonitorActive()) return;

      setV1MonitorError('');
      const st = (sr && sr.stats) || {};
      v1MonitorStats = st;
      const queue = tr && tr.queue;
      const tools = document.getElementById('queueTools');
      if (tools && queue) {
        tools.hidden = false;
        const button = document.getElementById('queueToggle');
        button.dataset.action = queue.paused ? 'resume' : 'pause';
        button.textContent = queue.paused ? '继续派发' : '暂停派发';
        document.getElementById('queueClear').disabled = !queue.queued;
        const wait = queue.estimated_wait_seconds;
        const eta = queue.paused ? ' · 已暂停' : queue.queued && wait != null ? ' · 新任务预计等待 ' + wait + ' 秒' : '';
        const warning = queue.database && !queue.database.ready ? ' · 数据库异常，请检查磁盘及权限' :
          queue.database && queue.database.backup_ok === false ? ' · 任务库备份失败' : '';
        document.getElementById('queueSummary').textContent =
          '执行 ' + queue.running + '/' + queue.workers + ' · 等待 ' + queue.queued + '/' + queue.capacity + eta + warning;
      }
      v1MonitorTasks = Array.isArray(tr && tr.tasks) ? tr.tasks : [];
      v1MonitorHasLoaded = true;

      const totalEl = document.getElementById('v1StatTotal');
      const rateEl = document.getElementById('v1StatRate');
      const latencyEl = document.getElementById('v1StatLatency');
      const activeEl = document.getElementById('v1StatActive');
      if (totalEl) totalEl.textContent = String(st.total ?? 0);
      if (rateEl) rateEl.textContent = formatV1SuccessRate(st);
      if (latencyEl) latencyEl.textContent = `${st.avg_latency_ms ?? 0}ms`;
      if (activeEl) activeEl.textContent = String(st.active_tasks ?? 0);

      renderV1TaskList();
      renderV1RecentCalls(st.recent || []);
    } catch (e) {
      if (e && e.name === 'AbortError') return;
      if (reqSeq !== v1MonitorSeq || !isV1MonitorActive()) return;
      const errMsg = `加载监控数据失败：${(e && e.message) ? e.message : '网络异常'}`;
      setV1MonitorError(errMsg);
      if (!v1MonitorHasLoaded) {
        const totalEl = document.getElementById('v1StatTotal');
        const rateEl = document.getElementById('v1StatRate');
        const latencyEl = document.getElementById('v1StatLatency');
        const activeEl = document.getElementById('v1StatActive');
        if (totalEl) totalEl.textContent = '—';
        if (rateEl) rateEl.textContent = '—';
        if (latencyEl) latencyEl.textContent = '—';
        if (activeEl) activeEl.textContent = '—';
        const taskBox = document.getElementById('v1TaskList');
        const callBox = document.getElementById('v1RecentCalls');
        if (taskBox) taskBox.innerHTML = '<div class="v1-mon-empty is-error">加载异步任务失败，请点击上方「重试」</div>';
        if (callBox) callBox.innerHTML = '<div class="v1-mon-empty is-error">加载调用记录失败，请点击上方「重试」</div>';
      }
    } finally {
      if (reqSeq === v1MonitorSeq) {
        v1MonitorInFlight = false;
        v1MonitorAbort = null;
      }
    }
  }

  async function changeQueue(action) {
    if (action === 'clear_pending' && !window.confirm('取消所有还在排队的任务？已开始的任务将继续运行。')) return;
    try {
      const result = await postJson('/api/v1-gateway/queue', { action });
      if (!result.ok) throw new Error();
      await refreshV1Monitor({ manual: true });
    } catch {
      toast('队列操作失败，请刷新状态后重试', false);
    }
  }

  async function cancelV1Task(id) {
    const tid = String(id || '').trim();
    if (!tid || v1CancellingTaskIds.has(tid)) return;
    v1CancellingTaskIds.add(tid);
    renderV1TaskList();
    try {
      const r = await postJson('/api/v1-gateway/tasks/cancel', { id: tid });
      toast((r && r.message) || (r && r.ok ? '任务已取消' : '取消失败'), !(r && r.ok === false));
      if (r && Array.isArray(r.tasks)) {
        v1MonitorTasks = r.tasks;
      }
      if (isV1MonitorActive()) {
        await refreshV1Monitor({ manual: true });
      }
    } catch (e) {
      toast('取消任务失败，请重试', false);
    } finally {
      v1CancellingTaskIds.delete(tid);
      renderV1TaskList();
    }
  }

  async function resetV1Stats() {
    const btn = document.getElementById('btnResetV1Stats');
    if (btn) btn.disabled = true;
    try {
      const r = await postJson('/api/v1-gateway/stats/reset', {});
      toast((r && r.message) || '统计已清零', !(r && r.ok === false));
      if (isV1MonitorActive()) {
        await refreshV1Monitor({ manual: true });
      }
    } catch (e) {
      toast('清零统计失败，请重试', false);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  function handleGlobalKeydown(ev) {
    if (!ev) return;
    if (ev.key === 'Tab') {
      const top = getTopModalEntry();
      if (!top) return;
      const ov = document.getElementById(top.id);
      if (!ov || !isModalOpen(top.id)) return;
      const focusables = getFocusableElements(ov);
      if (!focusables.length) {
        if (typeof ev.preventDefault === 'function') ev.preventDefault();
        return;
      }
      const active = typeof document !== 'undefined' ? document.activeElement : null;
      const idx = focusables.indexOf(active);
      if (typeof ev.preventDefault === 'function') ev.preventDefault();
      if (ev.shiftKey) {
        const prev = idx <= 0 ? focusables[focusables.length - 1] : focusables[idx - 1];
        safeFocus(prev);
      } else {
        const next = idx < 0 || idx >= focusables.length - 1 ? focusables[0] : focusables[idx + 1];
        safeFocus(next);
      }
      return;
    }

    if (ev.key === 'Escape') {
      const top = getTopModalEntry();
      if (top && isModalOpen(top.id)) {
        if (typeof ev.preventDefault === 'function') ev.preventDefault();
        if (top.id === 'v1Overlay') {
          closeV1Gateway();
        } else {
          closeModal(top.id);
        }
        return;
      }
      // 兼容直接通过 classList.add('show') 打开 v1Overlay 的测试场景
      if (isV1OverlayOpen()) {
        if (typeof ev.preventDefault === 'function') ev.preventDefault();
        closeV1Gateway();
        return;
      }
      const issuesDd = document.getElementById('issuesDropdown');
      if (issuesDd && !issuesDd.hidden) {
        if (typeof ev.preventDefault === 'function') ev.preventDefault();
        closeIssuesDropdown(true);
        return;
      }
      const opsDd = document.getElementById('opsDropdown');
      if (opsDd && opsDd.classList && opsDd.classList.contains('open')) {
        if (typeof ev.preventDefault === 'function') ev.preventDefault();
        closeOpsMenu(true);
      }
    }
  }

  if (typeof document !== 'undefined' && document.addEventListener) {
    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'hidden') return;
      if (isV1MonitorVisible() && !v1MonitorInFlight) {
        refreshV1Monitor({ source: 'auto' });
      }
      if (isLogDrawerOpen() && !logFetchInFlight) {
        refreshEmbeddedLog({ source: 'auto' });
      }
      if (!statusPollInFlight && mutatingCount === 0) {
        pollStatus({ source: 'auto' });
      }
    });
    document.addEventListener('keydown', handleGlobalKeydown);
  }

  function openAlertSettingsModal(opts = {}) {
    const d = stateData || {};
    const proxyInput = document.getElementById('cfgProxyUrl');
    if (proxyInput) proxyInput.value = d.proxy_url ?? '';
    const hint = document.getElementById('proxyDetectHint');
    if (hint) { hint.style.display = 'none'; hint.textContent = ''; }
    const notifyEl = document.getElementById('cfgNotifyEnabled');
    if (notifyEl) notifyEl.checked = d.notify_enabled !== false;
    const lowEl = document.getElementById('cfgLowCreditWarn');
    if (lowEl) lowEl.value = d.low_credit_warn ?? 200;
    const cookieEl = document.getElementById('cfgCookieExpireDays');
    if (cookieEl) cookieEl.value = d.cookie_expire_warn_days ?? 7;
    const idleEl = document.getElementById('cfgColabIdleStop');
    if (idleEl) idleEl.value = d.colab_idle_stop_minutes ?? 30;

    alertSettingsSnapshot = getAlertSettingsFormState();

    const focusProxy = !!(opts && opts.focusProxy);
    openModalDialog('alertSettingsModal', {
      initialFocus: focusProxy ? 'cfgProxyUrl' : undefined,
      focusFirstField: !focusProxy,
    });

    const wrap = document.getElementById('cfgProxyFieldWrap');
    if (wrap && wrap.classList) {
      wrap.classList.remove('field-highlight');
      if (focusProxy) {
        wrap.classList.add('field-highlight');
        if (typeof wrap.scrollIntoView === 'function') {
          try { wrap.scrollIntoView({ block: 'center', behavior: 'smooth' }); } catch (_) {}
        }
        clearTimeout(window._proxyFieldHighlightTimer);
        window._proxyFieldHighlightTimer = setTimeout(() => {
          if (wrap && wrap.classList) wrap.classList.remove('field-highlight');
        }, 3200);
      }
    }
  }

  async function detectLocalProxy() {
    const btn = document.getElementById('btnDetectProxy');
    const hint = document.getElementById('proxyDetectHint');
    if (btn) btn.disabled = true;
    try {
      const r = await fetch('/api/proxy/detect');
      const d = await r.json();
      const list = d.detected || [];
      if (list.length > 0) {
        document.getElementById('cfgProxyUrl').value = list[0].url;
        if (hint) {
          hint.style.display = 'block';
          hint.style.color = '#059669';
          hint.textContent = '✅ 已探测并填入：' + list.map(x => `${x.url} (${x.label})`).join(' / ');
        }
      } else {
        if (hint) {
          hint.style.display = 'block';
          hint.style.color = '#d97706';
          hint.textContent = '⚠️ 未探测到常见代理端口（7897 / 7890 / 10808 / 10809），可手动输入或留空直连。';
        }
      }
    } catch (e) {
      if (hint) {
        hint.style.display = 'block';
        hint.style.color = '#dc2626';
        hint.textContent = '探测失败：' + e;
      }
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function saveAlertSettings() {
    const payload = {
      proxy_url: (document.getElementById('cfgProxyUrl').value || '').trim(),
      notify_enabled: !!document.getElementById('cfgNotifyEnabled').checked,
      low_credit_warn: Math.max(0, parseInt(document.getElementById('cfgLowCreditWarn').value || '0', 10) || 0),
      cookie_expire_warn_days: Math.max(0, parseInt(document.getElementById('cfgCookieExpireDays').value || '0', 10) || 0),
      colab_idle_stop_minutes: Math.max(0, parseInt(document.getElementById('cfgColabIdleStop').value || '0', 10) || 0),
    };
    const r = await postJson('/api/settings', payload);
    if (r.status) applyState(r.status, true);
    alertSettingsSnapshot = getAlertSettingsFormState();
    toast(r.message || '设置已保存');
    closeModal('alertSettingsModal', { force: true });
    refreshPreflight(true);
  }

  const COLAB_PRESETS = {
    gpu_check: {
      gpu: 'T4',
      model: '',
      endpoint: '',
      code: `import subprocess, torch\nprint("CUDA available:", torch.cuda.is_available())\nif torch.cuda.is_available():\n    print("GPU:", torch.cuda.get_device_name(0))\nprint(subprocess.check_output(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv"]).decode())`,
    },
    voice_clone: {
      gpu: 'T4',
      model: 'colab/voice-clone',
      endpoint: 'POST /v1/audio/speech',
      code: `# 开源语音克隆环境就绪检查（对应 /v1/audio/speech model="colab/voice-clone"）\nimport subprocess, sys\nsubprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "f5-tts", "soundfile"])\nprint("F5-TTS installed! Ready for /v1/audio/speech (colab/voice-clone).")`,
    },
    talking_sonic: {
      gpu: 'T4',
      model: 'colab/talking-sonic',
      endpoint: 'POST /v1/videos',
      code: `# T4 3秒秒开全自动数字人口播：Sonic + spandrel RealESRGAN_x2plus 2x 超分\nimport subprocess, sys, torch\nprint("GPU:", torch.cuda.get_device_name(0) if torch.cuda.is_available() else "CPU")\nsubprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "spandrel", "opencv-python-headless"])\nprint("Sonic + spandrel RealESRGAN_x2plus ready for /v1/videos (colab/talking-sonic)!")`,
    },
    talking_minimax_h3: {
      gpu: 'A100',
      model: 'colab/talking-minimax-h3',
      endpoint: 'POST /v1/videos (需网页端先连 A100)',
      code: `# 6 模型实测 #1 精品数字人口播（MiniMax-H3 int8_convrot · A100 40GB）\n# 提示：受 colab-cli 老接口 503 限制，请点右上角「📓 A100 Notebook」在网页端连上 A100 后，本地网关会自动复用该会话！\nimport subprocess, urllib.request\nprint(subprocess.check_output(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv"]).decode())\ntry:\n    print("ComfyUI status:", urllib.request.urlopen("http://127.0.0.1:8188/system_stats", timeout=3).status)\nexcept Exception as e:\n    print("ComfyUI 尚未启动，请先在网页端 Notebook 运行 Cell 1-2:", e)`,
    },
    whisper_srt: {
      gpu: 'CPU',
      model: 'colab/whisper-srt',
      endpoint: 'POST /v1/audio/transcriptions',
      code: `# 免费 CPU 跑字级 SRT 字幕（对应 /v1/audio/transcriptions model="colab/whisper-srt"）\nimport subprocess, sys\nsubprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "faster-whisper"])\nfrom faster_whisper import WhisperModel\nprint("faster-whisper ready (CPU int8 / GPU large-v3-turbo).")`,
    },
    upscale_rife: {
      gpu: 'T4',
      model: 'colab/upscale-rife',
      endpoint: 'POST /v1/videos',
      code: `# spandrel + RealESRGAN_x2plus (FP16) AI 真超分检查（绕开 basicsr 兼容坑）\nimport subprocess, sys, torch\nprint("GPU:", torch.cuda.get_device_name(0) if torch.cuda.is_available() else "CPU")\nsubprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "spandrel", "opencv-python-headless"])\nprint("spandrel RealESRGAN_x2plus ready for /v1/videos (colab/upscale-rife)!")`,
    },
    foley_sfx: {
      gpu: 'T4',
      model: 'colab/foley',
      endpoint: 'POST /v1/audio/tasks',
      code: `# 画面驱动拟音 SFX 环境检查（对应 /v1/audio/tasks model="colab/foley"）\nimport subprocess, sys, torch\nprint("GPU:", torch.cuda.get_device_name(0) if torch.cuda.is_available() else "CPU")\nsubprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "git+https://github.com/hkchengrex/MMAudio.git"])\nprint("MMAudio ready for video-to-foley SFX!")`,
    },
    stem_split: {
      gpu: 'CPU',
      model: 'colab/stem-split',
      endpoint: 'POST /v1/audio/tasks',
      code: `# 免费 CPU 人声/伴奏分离检查（对应 /v1/audio/tasks model="colab/stem-split"）\nimport subprocess, sys\nsubprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "demucs", "soundfile"])\nprint("Demucs (htdemucs) ready for vocals/accompaniment separation!")`,
    },
    rmbg: {
      gpu: 'T4',
      model: 'colab/rmbg',
      endpoint: 'POST /v1/images/tasks',
      code: `# 智能透明背景抠图检查（对应 /v1/images/tasks model="colab/rmbg"）\nimport subprocess, sys\nsubprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "rembg[cpu]", "onnxruntime", "pillow"])\nfrom rembg import remove\nprint("RMBG / rembg ready for transparent PNG matting!")`,
    },
    video_to_gif: {
      gpu: 'CPU',
      model: 'colab/video-to-gif',
      endpoint: 'POST /v1/images/tasks',
      code: `# 免费 CPU 视频转高清循环 GIF 检查（对应 /v1/images/tasks model="colab/video-to-gif"）\nimport subprocess\nprint(subprocess.check_output(["ffmpeg", "-version"]).decode().splitlines()[0])\nprint("FFmpeg palettegen/paletteuse ready (0 CU on CPU)!")`,
    },
    kokoro_tts: {
      gpu: 'CPU',
      model: 'colab/kokoro-tts',
      endpoint: 'POST /v1/audio/speech',
      code: `# 免费 CPU 跑 Kokoro-82M 极速自然旁白（对应 /v1/audio/speech model="colab/kokoro-tts"）\nimport subprocess, sys\nsubprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "kokoro>=0.9.2", "soundfile", "misaki[zh]"])\nfrom kokoro import KPipeline\nprint("Kokoro-82M ready (CPU 1~2s TTS)!")`,
    },
    music_acestep: {
      gpu: 'T4',
      model: 'colab/music-acestep',
      endpoint: 'POST /v1/audio/tasks',
      code: `# ACE-Step 带歌词人声音乐生成检查（对应 /v1/audio/tasks model="colab/music-acestep"）\nimport subprocess, sys, torch\nprint("GPU:", torch.cuda.get_device_name(0) if torch.cuda.is_available() else "CPU")\nsubprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "git+https://github.com/ace-step/ACE-Step.git"])\nprint("ACE-Step ready (20s full vocal song on T4)!")`,
    },
    sdxl_lightning: {
      gpu: 'T4',
      model: 'colab/sdxl-lightning',
      endpoint: 'POST /v1/images/tasks',
      code: `# SDXL-Lightning 4 步极速生图检查（对应 /v1/images/tasks model="colab/sdxl-lightning"）\nimport subprocess, sys, torch\nprint("GPU:", torch.cuda.get_device_name(0) if torch.cuda.is_available() else "CPU")\nsubprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "diffusers", "transformers", "accelerate", "safetensors", "huggingface_hub"])\nprint("SDXL-Lightning 4-step ready (2~4s per 1024px image on T4)!")`,
    },
    ltx_video: {
      gpu: 'T4',
      model: 'colab/ltx-video',
      endpoint: 'POST /v1/videos',
      code: `# LTX-Video 2B 极速分镜视频检查（对应 /v1/videos model="colab/ltx-video"）\nimport subprocess, sys, torch\nprint("GPU:", torch.cuda.get_device_name(0) if torch.cuda.is_available() else "CPU")\nsubprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "diffusers>=0.32.0", "transformers", "accelerate", "sentencepiece", "imageio[ffmpeg]"])\nprint("LTX-Video 2B ready (20~40s storyboard clips on T4)!")`,
    },
  };

  function syncThemeBtn() {
    const btn = document.getElementById('btnThemeToggle');
    if (!btn) return;
    const isDark = document.documentElement.getAttribute('data-theme') !== 'light';
    btn.innerHTML = isDark ? ICON_SVG_SUN : ICON_SVG_MOON;
    btn.title = isDark ? '当前：午夜棱镜暗色（点此切为冰晶浅色）' : '当前：冰晶浅色（点此切为午夜棱镜暗色）';
    if (typeof btn.setAttribute === 'function') {
      btn.setAttribute('aria-label', isDark ? '切换为浅色主题' : '切换为暗色主题');
    }
  }

  function toggleTheme() {
    const cur = document.documentElement.getAttribute('data-theme') === 'light' ? 'light' : 'dark';
    const next = cur === 'dark' ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', next);
    try { localStorage.setItem('prismgate_theme', next); } catch (e) {}
    syncThemeBtn();
    toast(next === 'dark' ? '已切换为 Obsidian Prism 午夜棱镜暗色' : '已切换为 Crystal Daylight 冰晶浅色');
  }

  syncThemeBtn();

  function toggleOpsMenu(ev) {
    if (ev && typeof ev.stopPropagation === 'function') ev.stopPropagation();
    const dd = document.getElementById('opsDropdown');
    const btn = document.getElementById('btnOpsMenu');
    if (!dd) return;
    closeIssuesDropdown(false);
    const willOpen = !dd.classList.contains('open');
    dd.classList.toggle('open', willOpen);
    if (btn && typeof btn.setAttribute === 'function') {
      btn.setAttribute('aria-expanded', willOpen ? 'true' : 'false');
    }
    if (willOpen && typeof dd.querySelector === 'function') {
      safeFocus(dd.querySelector('button:not([disabled])'));
    }
  }

  function closeOpsMenu(restoreFocus = false) {
    const dd = document.getElementById('opsDropdown');
    const btn = document.getElementById('btnOpsMenu');
    if (dd) dd.classList.remove('open');
    if (btn && typeof btn.setAttribute === 'function') {
      btn.setAttribute('aria-expanded', 'false');
    }
    if (restoreFocus) safeFocus(btn);
  }

  function dismissOnboardingBanner() {
    window._onboardingForcePreview = false;
    try { localStorage.setItem('gm_onboarding_dismissed', '1'); } catch (e) {}
    const ob = document.getElementById('onboardingBanner');
    if (ob) ob.style.display = 'none';
  }

  function toggleOnboardingPreview() {
    const ob = document.getElementById('onboardingBanner');
    if (!ob) return;
    const isShown = ob.style.display === 'flex';
    if (isShown) {
      window._onboardingForcePreview = false;
      ob.style.display = 'none';
      toast('已隐藏新手引导条');
    } else {
      window._onboardingForcePreview = true;
      ob.style.display = 'flex';
      toast('已打开新手 3 步引导条预览');
    }
  }

  document.addEventListener('click', (ev) => {
    const wrap = document.getElementById('opsMenuWrap');
    if (wrap && typeof wrap.contains === 'function' && !wrap.contains(ev.target)) closeOpsMenu(false);
    const issueWrap = document.getElementById('issuesMenuWrap');
    if (issueWrap && typeof issueWrap.contains === 'function' && !issueWrap.contains(ev.target)) closeIssuesDropdown(false);
  });

  function onColabGpuChange() {
    const sel = document.getElementById('colabGpuSelect');
    const hint = document.getElementById('colabGpuHint');
    if (!sel || !hint) return;
    const v = String(sel.value || '').toUpperCase();
    hint.hidden = !(v === 'A100' || v === 'L4' || v === 'H100');
  }

  function applyColabPreset(key) {
    const p = COLAB_PRESETS[key];
    if (!p) return;
    const ta = document.getElementById('colabScriptInput');
    const sel = document.getElementById('colabGpuSelect');
    if (ta) ta.value = p.code;
    if (sel) sel.value = p.gpu;
    onColabGpuChange();
    const bar = document.getElementById('colabPresetModelBar');
    const midEl = document.getElementById('colabPresetModelId');
    const epEl = document.getElementById('colabPresetEndpoint');
    if (bar && midEl && epEl) {
      if (p.model) {
        midEl.textContent = p.model;
        epEl.textContent = p.endpoint ? `(${p.endpoint})` : '';
        bar.style.display = 'flex';
      } else {
        bar.style.display = 'none';
      }
    }
    toast('已填入场景模板并切换推荐加速器：' + p.gpu);
  }

  async function copyV1Field(id) {
    if (id === 'v1BaseUrl' || id === 'v1ApiKey') {
      if (!v1GatewayReady || !v1Info) {
        toast('聚合网关信息未就绪，无法复制', false);
        return;
      }
      const realVal = id === 'v1BaseUrl'
        ? String(v1Info.openai_base_url || '').trim()
        : String(v1Info.api_key || '').trim();
      if (!realVal) {
        toast('暂无可复制内容', false);
        return;
      }
      try {
        await navigator.clipboard.writeText(realVal);
        toast(id === 'v1ApiKey' ? '已复制真实 API Key' : '已复制 Base URL');
      } catch (e) {
        toast('复制失败，请手动选中', false);
      }
      return;
    }
    const el = document.getElementById(id);
    if (!el) return;
    try {
      await navigator.clipboard.writeText(el.textContent.trim());
      toast('已复制');
    } catch (e) {
      toast('复制失败，请手动选中', false);
    }
  }

  async function copyV1Code(indexOrBtn) {
    if (!v1GatewayReady || !v1Info) {
      toast('聚合网关信息未就绪，无法复制命令', false);
      return;
    }
    let idx = -1;
    if (typeof indexOrBtn === 'number') {
      idx = indexOrBtn;
    } else if (indexOrBtn && indexOrBtn.dataset && indexOrBtn.dataset.exampleIdx != null) {
      idx = Number(indexOrBtn.dataset.exampleIdx);
    }
    const realCode = idx >= 0 ? v1ExampleRealCodes[idx] : '';
    if (!realCode) {
      toast('暂无可复制命令', false);
      return;
    }
    try {
      await navigator.clipboard.writeText(realCode);
      toast('命令已复制');
    } catch (e) {
      toast('复制失败，请手动选中', false);
    }
  }

  function buildV1Examples(base, realKey, displayKey) {
    const makeList = (k) => [
      {
        title: 'Cursor / Cherry Studio / LobeChat 等客户端',
        desc: '在「自定义 OpenAI 服务商」里填这两项即可',
        lang: 'text',
        code: `Base URL：${base}
API Key： ${k}
模型名：  auto/chat-best（或具体模型 ID，见「可用模型」页）

Base URL 已包含 /v1，客户端只需填到这一层。`
      },
      {
        title: 'curl：列出所有模型（含能力分类与梯队）',
        desc: '确认 Key 可用、查看完整模型清单与能力画像',
        lang: 'bash',
        code: `curl ${base}/models \\
  -H "Authorization: Bearer ${k}"`
      },
      {
        title: 'curl：文本对话（智能选择旗舰模型）',
        desc: '同步返回，支持 auto/chat-best 或任意具体模型名',
        lang: 'bash',
        code: `curl ${base}/chat/completions \\
  -H "Authorization: Bearer ${k}" \\
  -H "Content-Type: application/json" \\
  -d '{
    "model": "auto/chat-best",
    "messages": [{"role": "user", "content": "你好"}]
  }'`
      },
      {
        title: 'curl：生图（异步任务）',
        desc: 'auto/image-best 自动路由到当前最稳的旗舰生图模型',
        lang: 'bash',
        code: `# 1. 提交任务
curl ${base}/images/tasks \\
  -H "Authorization: Bearer ${k}" \\
  -H "Content-Type: application/json" \\
  -d '{"model": "auto/image-best", "prompt": "一只橘猫"}'

# 2. 用返回的 id 轮询
curl ${base}/images/tasks/<任务id> \\
  -H "Authorization: Bearer ${k}"`
      },
      {
        title: 'curl：音乐 / 音频（异步任务）',
        desc: 'auto/music-best 自动优先免积分旗舰音乐模型',
        lang: 'bash',
        code: `curl ${base}/audio/tasks \\
  -H "Authorization: Bearer ${k}" \\
  -H "Content-Type: application/json" \\
  -d '{"model": "auto/music-best", "prompt": "calm lo-fi guitar"}'`
      },
    ];
    const realList = makeList(realKey);
    const displayList = makeList(displayKey);
    return realList.map((item, idx) => ({
      title: item.title,
      desc: item.desc,
      lang: item.lang,
      realCode: item.code,
      displayCode: displayList[idx].code,
    }));
  }

  function renderV1ConnectView() {
    const baseEl = document.getElementById('v1BaseUrl');
    const keyEl = document.getElementById('v1ApiKey');
    const toggleBtn = document.getElementById('btnToggleV1Key');
    const exBox = document.getElementById('v1Examples');

    if (!v1GatewayReady || !v1Info) {
      v1ExampleRealCodes = [];
      setV1ConnectButtonsDisabled(true);
      if (toggleBtn) {
        toggleBtn.setAttribute('aria-pressed', 'false');
        toggleBtn.textContent = '显示';
      }
      if (keyEl) keyEl.dataset.masked = 'true';
      if (exBox) exBox.innerHTML = '';
      return;
    }

    const base = String(v1Info.openai_base_url || '');
    const realKey = String(v1Info.api_key || '');
    const shownKey = v1KeyRevealed ? realKey : maskV1ApiKey(realKey);

    if (baseEl) baseEl.textContent = base || '—';
    if (keyEl) {
      keyEl.textContent = shownKey;
      keyEl.dataset.masked = v1KeyRevealed ? 'false' : 'true';
    }
    setV1ConnectButtonsDisabled(false);
    if (toggleBtn) {
      toggleBtn.setAttribute('aria-pressed', v1KeyRevealed ? 'true' : 'false');
      toggleBtn.textContent = v1KeyRevealed ? '隐藏' : '显示';
    }

    renderV1Examples(base, realKey, shownKey);
  }

  async function refreshV1Gateway() {
    const reqSeq = ++v1GatewayLoadSeq;
    v1Info = null;
    v1GatewayReady = false;
    v1KeyRevealed = false;
    v1ExampleRealCodes = [];
    setV1ConnectError('');
    setV1ConnectButtonsDisabled(true);
    const baseEl = document.getElementById('v1BaseUrl');
    const keyEl = document.getElementById('v1ApiKey');
    const exBox = document.getElementById('v1Examples');
    if (baseEl) baseEl.textContent = '加载中…';
    if (keyEl) {
      keyEl.textContent = '加载中…';
      keyEl.dataset.masked = 'true';
    }
    if (exBox) exBox.innerHTML = '';

    let gw = null;
    try {
      const d = await _fetchJsonChecked('/api/v1-gateway');
      gw = d && d.gateway ? d.gateway : null;
      if (!gw || !gw.openai_base_url) {
        throw new Error('聚合网关配置缺失');
      }
    } catch (e) {
      if (reqSeq !== v1GatewayLoadSeq) return;
      v1Info = null;
      v1GatewayReady = false;
      v1KeyRevealed = false;
      v1ExampleRealCodes = [];
      if (baseEl) baseEl.textContent = '加载失败';
      if (keyEl) {
        keyEl.textContent = '加载失败';
        keyEl.dataset.masked = 'true';
      }
      ['v1AuthState', 'v1Concurrency', 'v1ModelTotal'].forEach((id) => {
        const el = document.getElementById(id);
        if (el) el.textContent = '—';
      });
      renderV1ConnectView();
      const errMsg = `读取聚合网关信息失败：${(e && e.message) ? e.message : '网络异常'}`;
      setV1ConnectError(errMsg);
      toast('读取聚合网关信息失败', false);
      return;
    }

    if (reqSeq !== v1GatewayLoadSeq) return;
    v1Info = gw;
    v1GatewayReady = true;
    v1KeyRevealed = false;
    setV1ConnectError('');

    const authEl = document.getElementById('v1AuthState');
    const concEl = document.getElementById('v1Concurrency');
    const totalEl = document.getElementById('v1ModelTotal');
    if (authEl) authEl.textContent = v1Info.auth_required ? 'Bearer Key' : '本机免鉴权';
    if (concEl) concEl.textContent = v1Info.max_concurrent + ' 个';
    if (totalEl) totalEl.textContent = v1Info.model_total + ' 个';

    renderV1ConnectView();
    renderV1Endpoints();
    await loadV1Models(v1Info.api_key);
  }

  /** 按客户端类型给出可直接照抄的接入示例（展示脱敏、复制真实命令）。 */
  function renderV1Examples(base, realKey, displayKey) {
    const shownKey = displayKey !== undefined ? displayKey : (v1KeyRevealed ? realKey : maskV1ApiKey(realKey));
    const examples = buildV1Examples(base, realKey, shownKey);
    v1ExampleRealCodes = examples.map((ex) => ex.realCode);

    const exBox = document.getElementById('v1Examples');
    if (!exBox) return;
    exBox.innerHTML = examples.map((ex, idx) => `
      <div class="v1-example">
        <div class="v1-example-head">
          <div class="v1-example-title">
            ${escapeHtml(ex.title)}
            <span class="v1-example-desc">${escapeHtml(ex.desc)}</span>
          </div>
          <button class="btn btn-sm v1-copy-example-btn" type="button" data-example-idx="${idx}" onclick="copyV1Code(this)">复制</button>
        </div>
        <div class="v1-example-body">
          <code class="v1-example-code">${escapeHtml(ex.displayCode)}</code>
        </div>
      </div>
    `).join('');
  }

  function renderV1Endpoints() {
    const eps = v1Info.endpoints || [];
    document.getElementById('v1Endpoints').innerHTML = eps.map((e) => `
      <div class="v1-ep">
        <span class="v1-method ${e.method.toLowerCase()}">${e.method}</span>
        <div class="v1-ep-main">
          <div class="v1-path">${e.path}</div>
          <div class="v1-ep-desc">${e.desc}</div>
        </div>
      </div>
    `).join('');
  }

  async function loadV1Models(apiKey) {
    const token = apiKey || (v1Info && v1Info.api_key) || '';
    try {
      const r = await fetch(`/v1/models`, {
        headers: token ? { Authorization: `Bearer ${token}` } : {},
      });
      const d = await r.json();
      v1Models = d.data || [];
    } catch (e) {
      v1Models = [];
    }
    renderV1CatFilter();
    renderV1Models();
  }

  let v1TierFilter = 'all';

  function renderV1CatFilter() {
    const counts = {};
    for (const m of v1Models) {
      if (m.is_alias) continue;
      const c = m.category || 'unknown';
      counts[c] = (counts[c] || 0) + 1;
    }
    const realTotal = v1Models.filter((m) => !m.is_alias).length;
    const order = ['all', 'text', 'image', 'video', 'music', 'audio'];
    const label = { all: '全部' };
    document.getElementById('v1CatFilter').innerHTML = order
      .filter((k) => k === 'all' || counts[k])
      .map((k) => {
        const n = k === 'all' ? realTotal : counts[k];
        return `<button class="v1-cat-btn ${v1CatFilter === k ? 'active' : ''}"
                  onclick="setV1Cat('${k}')">${label[k] || V1_CAT_LABEL[k] || k} ${n}</button>`;
      })
      .join('');

    const tierEl = document.getElementById('v1TierFilter');
    if (tierEl) {
      const tiers = [
        ['all', '全部梯队'],
        ['auto', 'auto/*'],
        ['S', 'S 旗舰'],
        ['A', 'A 均衡'],
        ['B', 'B 轻量'],
        ['Legacy', '旧代'],
      ];
      tierEl.innerHTML = tiers.map(([k, txt]) =>
        `<button class="v1-cat-btn ${v1TierFilter === k ? 'active' : ''}" onclick="setV1Tier('${k}')">${txt}</button>`
      ).join('');
    }
  }

  function setV1Cat(cat) {
    v1CatFilter = cat;
    renderV1CatFilter();
    renderV1Models();
  }

  function setV1Tier(tier) {
    v1TierFilter = tier;
    if (tier === 'B' || tier === 'Legacy') {
      const cb = document.getElementById('v1OnlyRecommended');
      if (cb) cb.checked = false;
    }
    renderV1CatFilter();
    renderV1Models();
  }

  function copyModelId(id) {
    navigator.clipboard.writeText(id).then(() => toast(`已复制模型 ID：${id}`)).catch(() => toast('复制失败', false));
  }

  function renderV1Models() {
    const kw = (document.getElementById('v1ModelSearch').value || '').trim().toLowerCase();
    const onlyRecEl = document.getElementById('v1OnlyRecommended');
    const onlyRec = onlyRecEl ? onlyRecEl.checked : false;

    const list = v1Models.filter((m) => {
      if (v1CatFilter !== 'all' && (m.category || '') !== v1CatFilter) return false;
      if (v1TierFilter === 'auto' && !m.is_alias) return false;
      if (v1TierFilter !== 'all' && v1TierFilter !== 'auto') {
        if (m.is_alias || (m.tier || '') !== v1TierFilter) return false;
      }
      if (onlyRec && !kw && v1TierFilter === 'all' && !m.recommended && !m.is_alias) return false;
      if (!kw) return true;
      const hay = [
        m.id, m.gateway, m.gateway_name, m.sub_category_label, m.use_case,
        ...(m.tags || []), ...(m.targets || []),
      ].join(' ').toLowerCase();
      return hay.includes(kw);
    });

    const box = document.getElementById('v1ModelList');
    if (window.PrismGateModelDetails) {
      window.PrismGateModelDetails.renderModels(box, list, {
        allModels: v1Models,
        catLabels: V1_CAT_LABEL,
        gateway: v1GatewayReady && v1Info ? {
          baseUrl: v1Info.openai_base_url || '',
          apiKey: v1Info.api_key || '',
          authRequired: !!v1Info.auth_required,
          ready: true,
        } : { ready: false },
        maskApiKey: maskV1ApiKey,
        toast, copyModelId,
      });
      return;
    }
    if (list.length === 0) {
      box.innerHTML = '<div class="v1-model-empty">没有匹配的模型（可取消勾选「仅看主力推荐」查看全部）</div>';
      return;
    }

    const tierStyle = (t, isAlias) => {
      if (isAlias) return 'color:#0f766e;background:#f0fdfa;border:1px solid #99f6e4;';
      if (t === 'S') return 'color:#b45309;background:#fef3c7;border:1px solid #fcd34d;';
      if (t === 'A') return 'color:#6d28d9;background:#f5f3ff;border:1px solid #ddd6fe;';
      if (t === 'B') return 'color:#1d4ed8;background:#eff6ff;border:1px solid #bfdbfe;';
      return 'color:#64748b;background:#f1f5f9;border:1px solid #cbd5e1;';
    };

    const healthBadge = (h) => {
      const st = (h && h.status) || '';
      if (st === 'passed') return '<span style="font-size:10px;color:#047857;background:#ecfdf5;border:1px solid #a7f3d0;padding:1px 5px;border-radius:4px;">✅ 实测可用</span>';
      if (st === 'failed') return '<span style="font-size:10px;color:#b91c1c;background:#fef2f2;border:1px solid #fecaca;padding:1px 5px;border-radius:4px;">❌ 近期失败</span>';
      if (st === 'partial') return '<span style="font-size:10px;color:#b45309;background:#fffbeb;border:1px solid #fde68a;padding:1px 5px;border-radius:4px;">⚠️ 部分可用</span>';
      return '';
    };

    const groups = new Map();
    for (const m of list) {
      const gKey = m.is_alias
        ? '0_alias'
        : `${m.category || 'other'}::${m.sub_category_label || V1_CAT_LABEL[m.category] || '其他'}`;
      const gTitle = m.is_alias
        ? '智能场景路由（推荐接入方直接填，自动选最强 + 容灾切换）'
        : `${V1_CAT_LABEL[m.category] || m.category || '其他'} · ${m.sub_category_label || '通用'}`;
      if (!groups.has(gKey)) groups.set(gKey, { title: gTitle, items: [] });
      groups.get(gKey).items.push(m);
    }

    const htmlParts = [];
    for (const [, grp] of groups) {
      grp.items.sort((a, b) => (a.tier_rank ?? 9) - (b.tier_rank ?? 9));
      const rowsHtml = grp.items.map((m) => {
        const jsId = JSON.stringify(m.id).replace(/"/g, '&quot;');
        const tBadge = m.is_alias
          ? `<span style="font-size:10px;font-weight:700;padding:1px 6px;border-radius:999px;${tierStyle('', true)}">智能路由</span>`
          : `<span style="font-size:10px;font-weight:700;padding:1px 6px;border-radius:999px;${tierStyle(m.tier, false)}">${escapeHtml(m.tier || 'A')}</span>`;
        const tagsHtml = (m.tags || []).map((tg) =>
          `<span style="font-size:10px;color:#475569;background:#f8fafc;border:1px solid #e2e8f0;padding:1px 5px;border-radius:4px;">${escapeHtml(tg)}</span>`
        ).join('');
        const targetHint = m.is_alias && m.targets && m.targets.length
          ? `<div style="font-size:11px;color:#64748b;margin-top:2px;">候选链：<code>${escapeHtml(m.targets.join(' → '))}</code></div>`
          : '';
        return `
          <div style="border:1px solid #e2e8f0;border-radius:8px;padding:8px 10px;background:#fff;display:flex;flex-direction:column;gap:4px;">
            <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
              <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
                <code style="font-size:12px;font-weight:600;color:#0f172a;">${escapeHtml(m.id)}</code>
                ${tBadge}
                <span style="font-size:11px;color:#64748b;">${escapeHtml(m.gateway_name || m.gateway || '')}</span>
                ${healthBadge(m.health)}
              </div>
              <button class="btn btn-sm" style="padding:2px 8px;font-size:11px;" onclick="copyModelId(${jsId})">复制 ID</button>
            </div>
            <div style="font-size:11px;color:#334155;">${escapeHtml(m.use_case || '')}</div>
            ${targetHint}
            ${tagsHtml ? `<div style="display:flex;gap:4px;flex-wrap:wrap;margin-top:2px;">${tagsHtml}</div>` : ''}
          </div>
        `;
      }).join('');
      htmlParts.push(`
        <div style="display:flex;flex-direction:column;gap:6px;">
          <div style="font-size:12px;font-weight:700;color:#334155;padding:2px 2px 0;">${escapeHtml(grp.title)} <span style="font-weight:400;color:#94a3b8;">(${grp.items.length})</span></div>
          ${rowsHtml}
        </div>
      `);
    }
    box.innerHTML = htmlParts.join('');
  }

  async function regenV1Key() {
    if (!confirm('重新生成后旧 Key 立即失效，下游配置需同步更新。继续？')) return;
    try {
      const d = await postJson('/api/v1-gateway/key', { action: 'regenerate' });
      if (d && d.ok === false) {
        toast(d.message || '重新生成 Key 失败', false);
        return;
      }
      v1KeyRevealed = false;
      await refreshV1Gateway();
      toast((d && d.message) || '已重新生成');
    } catch (e) {
      toast('重新生成 Key 失败，请重试', false);
    }
  }


  async function openTestModal(id, name) {
    currentTestServiceId = id;
    refImagesDataUrls = [];
    renderRefImages();
    document.getElementById('testTitle').textContent = `多模态模型在线测试 — ${name}`;
    document.getElementById('testResult').innerHTML = '正在加载该网关支持的模型与分类...';
    openModalDialog('testModal');

    const r = await fetch(`/api/models?id=${encodeURIComponent(id)}`);
    const d = await r.json();
    allModels = d.models || [];
    modelCounts = d.counts || { all: allModels.length, text: 0, image: 0, video: 0, music: 0, audio: 0 };

    if (id === 'flow2api' && modelCounts.image > 0) currentCategory = 'image';
    else if (id === 'flowmusic2api' && modelCounts.music > 0) currentCategory = 'music';
    else if (modelCounts.text > 0) currentCategory = 'text';
    else currentCategory = 'all';

    renderCategoryTabs();
    filterModelsByCategory(d.default_model);
    document.getElementById('testResult').innerHTML = '已就绪，选择模型并调整参数后点击「发送测试请求」。';
  }

  function renderCategoryTabs() {
    const box = document.getElementById('catTabs');
    box.innerHTML = CAT_LABELS.map(c => {
      const cnt = modelCounts[c.key] || 0;
      if (c.key !== 'all' && cnt === 0) return '';
      const active = currentCategory === c.key ? 'active' : '';
      return `
        <button class="cat-tab ${active}" onclick="switchCategory('${c.key}')">
          <span>${c.label}</span>
          <span class="cat-count">${cnt}</span>
        </button>
      `;
    }).join('');
  }

  function switchCategory(cat) {
    currentCategory = cat;
    renderCategoryTabs();
    filterModelsByCategory();
  }

  function filterModelsByCategory(preferredModel) {
    const sel = document.getElementById('testModelSelect');
    const list = currentCategory === 'all'
      ? allModels
      : allModels.filter(m => m.category === currentCategory);

    list.sort((a, b) => ({passed:0,partial:1,untested:2,stale:3,failed:4}[a.health?.status] ?? 2) - ({passed:0,partial:1,untested:2,stale:3,failed:4}[b.health?.status] ?? 2));
    sel.replaceChildren(...list.map(m => new Option(`[${m.health?.label || '未测试'}] ${m.id}`, m.id)));
    if (preferredModel && list.some(m => m.id === preferredModel)) {
      sel.value = preferredModel;
    }
    onModelChange();
  }

  function getSelectedModelMeta() {
    const mid = document.getElementById('testModelSelect').value;
    return allModels.find(m => m.id === mid) || { id: mid, category: 'text', subtype: 'chat', protocols: ['chat'] };
  }

  function escapeHtml(value) {
    const el = document.createElement('span'); el.textContent = String(value ?? ''); return el.innerHTML;
  }
  const esc = escapeHtml;

  function renderModelHealth(meta) {
    const h = meta.health || {label:'未测试',message:'模型目录可见不代表生成可用'};
    document.getElementById('modelHintText').textContent = `${h.label} ${h.checked_at ? new Date(h.checked_at).toLocaleString() : ''} · ${h.message}。${meta.parameter_note || ''}`;
  }

  function onModelChange() {
    const meta = getSelectedModelMeta();
    const names = {chat_completions:'OpenAI 聊天接口',gemini_native:'Gemini 原生接口',openai_images:'OpenAI 图片接口',openai_videos:'OpenAI 视频接口'};
    document.getElementById('testProtocolSelect').replaceChildren(...(meta.protocols || []).map(p => new Option(names[p] || p,p)));
    document.getElementById('paramBoxTitle').textContent = `${meta.category_label || '模型'} · ${meta.badge || ''}`;
    const grid = document.getElementById('dynamicParamsGrid');
    let html = '';
    if (meta.aspect_ratios?.length) html += `<div><label>画幅比例（不保证固定像素尺寸）</label><select id="paramAspectRatio">${meta.aspect_ratios.map(v => `<option value="${escapeHtml(v)}">${escapeHtml(v || '跟随模型默认')}</option>`).join('')}</select></div>`;
    if (meta.durations?.length) html += `<div><label>时长（秒）</label><select id="paramDuration">${meta.durations.map(v => `<option value="${escapeHtml(v)}">${escapeHtml(v || '默认')}</option>`).join('')}</select></div>`;
    if (meta.requires_video_id) html += '<div><label>源视频 Media ID</label><input id="paramVideoExtra" placeholder="填写已有视频的 Media ID"></div>';
    if (meta.supports_temperature) html += '<div><label>Temperature（实际效果由上游决定）</label><input id="paramTemp" type="number" min="0" max="2" step="0.1" value="0.7"></div>';
    html += `<div><label>生成模式</label><div>${escapeHtml((meta.modes_supported || []).join('；'))}</div></div>`;
    grid.innerHTML = html;
    document.getElementById('refImagesSection').style.display = meta.supports_images ? 'block' : 'none';
    document.getElementById('refImagesLabel').textContent = meta.image_hint || '';
    const prompt = document.getElementById('testPrompt');
    if (prompt.dataset.model !== meta.id) {
      prompt.value = meta.default_prompt || '';
      prompt.dataset.model = meta.id;
      refImagesDataUrls = []; renderRefImages();
    }
    renderModelHealth(meta);
  }

  function handleImageFiles(files) {
    Array.from(files || []).forEach(file => {
      if (!file.type.startsWith('image/')) return;
      const reader = new FileReader();
      reader.onload = e => {
        if (refImagesDataUrls.length < (getSelectedModelMeta().max_images || 0)) {
          refImagesDataUrls.push(e.target.result);
          renderRefImages();
          onModelChange();
        }
      };
      reader.readAsDataURL(file);
    });
    document.getElementById('refImageInput').value = '';
  }

  function removeRefImage(idx) {
    refImagesDataUrls.splice(idx, 1);
    renderRefImages();
    onModelChange();
  }

  function clearRefImages() {
    refImagesDataUrls = [];
    renderRefImages();
    onModelChange();
  }

  function renderRefImages() {
    const box = document.getElementById('imgThumbs');
    const clearBtn = document.getElementById('btnClearImgs');
    clearBtn.style.display = refImagesDataUrls.length ? 'inline-flex' : 'none';
    box.innerHTML = refImagesDataUrls.map((url, idx) => `
      <div class="img-thumb" title="第 ${idx + 1} 张参考图">
        <img src="${url}">
        <span class="del" onclick="removeRefImage(${idx})">×</span>
      </div>
    `).join('');
  }

  window.addEventListener('paste', e => {
    if (!document.getElementById('testModal').classList.contains('show')) return;
    const items = (e.clipboardData || {}).items || [];
    const files = [];
    for (let i = 0; i < items.length; i++) {
      if (items[i].type.indexOf('image') !== -1) {
        const f = items[i].getAsFile();
        if (f) files.push(f);
      }
    }
    if (files.length) {
      handleImageFiles(files);
      toast(`已从剪贴板粘贴 ${files.length} 张参考图`);
    }
  });

  async function runModelTest() {
    const btn = document.getElementById('btnRunTest');
    const resBox = document.getElementById('testResult');
    const meta = getSelectedModelMeta();
    const protocol = document.getElementById('testProtocolSelect').value;
    const prompt = document.getElementById('testPrompt').value;
    const aspectEl = document.getElementById('paramAspectRatio');
    const tempEl = document.getElementById('paramTemp');
    const extraEl = document.getElementById('paramVideoExtra');
    const durationEl = document.getElementById('paramDuration');

    btn.disabled = true;
    btn.textContent = '请求生成中...';
    resBox.innerHTML = '⏳ 正在向网关发送请求，请稍候...';

    try {
      const r = await postJson('/api/test-model', {
        id: currentTestServiceId,
        model: meta.id,
        category: meta.category,
        protocol: protocol,
        prompt: prompt,
        images: meta.supports_images ? refImagesDataUrls : [],
        duration: durationEl ? durationEl.value : '',
        aspect_ratio: aspectEl ? aspectEl.value : '',
        temperature: tempEl ? parseFloat(tempEl.value || '0.7') : null,
        video_media_id: extraEl ? extraEl.value.trim() : ''
      });

      if (r.health) {
        meta.health = r.health;
        const option = document.getElementById('testModelSelect').selectedOptions[0];
        if (option) option.textContent = `[${r.health.label}] ${meta.id}`;
        renderModelHealth(meta);
      }
      if (!r.ok) {
        const msText = r.elapsed_ms ? `${r.elapsed_ms} ms` : (r.elapsed_sec ? `${r.elapsed_sec} s` : '');
        resBox.innerHTML = `<div style="color:#b91c1c;font-weight:600;">❌ 测试失败 ${msText ? `(${msText})` : ''}</div><div style="margin-top:6px;white-space:pre-wrap;">${escapeHtml(r.error || '未知错误')}</div>`;
      } else {
        const msText = r.elapsed_ms ? `${r.elapsed_ms} ms` : (r.elapsed_sec ? `${r.elapsed_sec} s` : '');
        const imgs = [...(r.images || []), ...(r.image_url ? [r.image_url] : [])];
        const vids = [...(r.videos || []), ...(r.video_url ? [r.video_url] : [])];
        const auds = [...(r.audios || []), ...(r.audio_url ? [r.audio_url] : [])];
        let mediaHtml = '';
        for (const u of imgs) mediaHtml += `<img src="${u}" alt="generated">`;
        for (const u of vids) mediaHtml += `<video src="${u}" controls autoplay loop></video>`;
        for (const u of auds) mediaHtml += `<audio src="${u}" controls autoplay></audio>`;
        resBox.innerHTML = `
          <div style="color:#047857;font-weight:600;">✅ 已取得预期类型响应（参数与质量需验收） ${msText ? `(${msText})` : ''}</div>
          ${mediaHtml}
          ${r.text ? `<div style="margin-top:8px;font-size:12px;color:#475569;white-space:pre-wrap;">${escapeHtml(r.text)}</div>` : ''}
        `;
      }
    } catch (e) {
      resBox.innerHTML = `<div style="color:#b91c1c;">请求异常: ${e}</div>`;
    } finally {
      btn.disabled = false;
      btn.textContent = '发送测试请求';
    }
  }

  function renderAdminAuthState(st) {
    if (!st) return;
    document.getElementById('aaUsername').value = st.unified_username || 'admin';
    document.getElementById('aaPassword').value = '';
    document.getElementById('aaMuseKey').value = '';
    document.getElementById('aaGrokCurrent').value = '';
    document.getElementById('aaGrokRecovery').hidden = !(st.gateways || []).some(
      g => g.id === 'grok2api' && g.has_password && !g.synced);
    document.getElementById('aaLocalNoAuth').checked = !!st.local_no_auth;
    document.getElementById('aaAutoLogin').checked = !!st.auto_login_enabled;
    document.getElementById('aaMuseHint').textContent = st.muse_has_key ? `(当前: ${st.muse_key_masked})` : '(未配置)';
    const list = document.getElementById('adminAuthStatusList');
    list.innerHTML = (st.gateways || []).map(g => `
      <div style="display:flex;align-items:center;justify-content:space-between;padding:6px 10px;border:1px solid #e2e8f0;border-radius:8px;background:#fff;">
        <div><strong>${escapeHtml(g.name)}</strong> <span style="color:#64748b;margin-left:6px;">用户: ${escapeHtml(g.username || '-')}</span></div>
        <div style="display:flex;align-items:center;gap:8px;">
          <span style="color:#0f766e;background:#f0fdfa;border:1px solid #ccfbf1;padding:2px 8px;border-radius:999px;font-size:11px;">${escapeHtml(g.mode || '')}</span>
          <span style="color:${g.has_password ? '#047857' : '#b45309'};font-size:11px;">${g.has_password ? '已设密钥/密码' : '未设置'}</span>
        </div>
      </div>
    `).join('');
    adminAuthSnapshot = getAdminAuthFormState();
  }

  async function openAdminAuthModal() {
    adminAuthSnapshot = null;
    openModalDialog('adminAuthModal', { focusFirstField: true });
    document.getElementById('adminAuthStatusList').innerHTML = '<div style="color:#64748b;">正在读取各网关后台配置...</div>';
    try {
      const r = await fetch('/api/admin-auth');
      const d = await r.json();
      if (d.ok) renderAdminAuthState(d.state);
      else toast('读取后台配置失败', false);
    } catch (e) {
      toast('读取后台配置异常: ' + e, false);
    }
  }

  async function saveAdminAuth() {
    const btn = document.getElementById('btnSaveAdminAuth');
    btn.disabled = true;
    btn.textContent = '⏳ 正在同步并重启受影响网关...';
    mutatingCount++;
    try {
      const payload = {
        username: document.getElementById('aaUsername').value.trim() || 'admin',
        password: document.getElementById('aaPassword').value,
        local_no_auth: document.getElementById('aaLocalNoAuth').checked,
        auto_login_enabled: document.getElementById('aaAutoLogin').checked,
        muse_key: document.getElementById('aaMuseKey').value.trim(),
        grok_current_password: document.getElementById('aaGrokCurrent').value,
      };
      document.getElementById('aaGrokCurrent').value = '';
      const d = await postJson('/api/admin-auth', payload);
      toast(d.message || (d.ok ? '已保存' : '保存失败'), d.ok);
      if (d.state) renderAdminAuthState(d.state);
      if (d.status) applyState(d.status);
    } catch (e) {
      toast('保存失败: ' + e, false);
    } finally {
      mutatingCount = Math.max(0, mutatingCount - 1);
      btn.disabled = false;
      btn.textContent = '保存并同步到各网关';
    }
  }

  function renderAccountSyncState(st) {
    const box = document.getElementById('accountSyncList');
    if (!st) return;
    const allBtn = document.getElementById('btnSyncAllAccounts');
    if (allBtn) {
      allBtn.disabled = !!st.healing;
      allBtn.textContent = st.healing ? '批量同步中...' : '全部同步';
    }
    if (!st.chrome_available) {
      box.innerHTML = '<div style="color:#b91c1c;font-size:12px;">未检测到本机 Chrome 或 Edge 浏览器，无法启动独立登录窗口。</div>';
      return;
    }
    const list = st.accounts || [];
    if (!list.length) {
      box.innerHTML = '<div style="color:#64748b;font-size:12px;padding:12px;text-align:center;">暂无已纳管账号，请在上方输入 Google 邮箱添加。</div>';
      return;
    }
    box.innerHTML = list.map(a => {
      const em = escapeHtml(a.email);
      const jsEm = JSON.stringify(a.email).replace(/"/g, '&quot;');
      const syncTime = a.last_sync_at ? new Date(a.last_sync_at * 1000).toLocaleString() : '从未同步';
      const cdTag = a.cooldown_left_min > 0 ? `<span class="pg-badge pg-badge-muted">防风控冷却 ${a.cooldown_left_min}m</span>` : '';
      const pausedList = Array.isArray(a.heal_paused_targets) ? a.heal_paused_targets : [];
      const pausedTag = pausedList.length > 0
        ? `<span class="pg-badge pg-badge-err" title="连续自动续登失败已熔断暂停，请点「登录」人工重新认证">需人工重登: ${escapeHtml(pausedList.join(','))}</span>`
        : '';
      const profTag = a.profile_ready
        ? `<span class="pg-badge pg-badge-ok">支持后台无窗续登</span>`
        : `<span class="pg-badge pg-badge-warn">需先登录一次</span>`;
      const tierStyles = {
        Ultra: 'color:#b45309;background:#fef3c7;border:1px solid #fcd34d;',
        Pro: 'color:#6d28d9;background:#f5f3ff;border:1px solid #ddd6fe;',
        Plus: 'color:#1d4ed8;background:#eff6ff;border:1px solid #bfdbfe;',
        Free: 'color:#475569;background:#f1f5f9;border:1px solid #cbd5e1;',
      };
      const tierTag = a.tier
        ? `<span style="font-size:11px;font-weight:600;padding:1px 7px;border-radius:999px;${tierStyles[a.tier] || tierStyles.Free}">${escapeHtml(a.tier)}</span>`
        : `<span style="font-size:11px;color:#94a3b8;background:#f8fafc;border:1px solid #e2e8f0;padding:1px 6px;border-radius:999px;">未知订阅</span>`;
      const openTag = a.browser_open
        ? `<span style="font-size:11px;color:#1d4ed8;background:#eff6ff;border:1px solid #bfdbfe;padding:1px 6px;border-radius:999px;">登录窗口已开</span>`
        : '';
      const liveMeta = {
        ok: { text: '● 实时正常', style: 'color:#047857;background:#ecfdf5;border:1px solid #a7f3d0;' },
        warn: { text: '● 含续期告警', style: 'color:#b45309;background:#fffbeb;border:1px solid #fde68a;' },
        err: { text: '● 含离线/过期', style: 'color:#b91c1c;background:#fef2f2;border:1px solid #fecaca;' },
        offline: { text: '● 网关未运行', style: 'color:#64748b;background:#f8fafc;border:1px solid #e2e8f0;' },
      };
      const lm = liveMeta[a.live_status] || liveMeta.offline;
      const liveTag = `<span style="font-size:11px;font-weight:600;padding:1px 7px;border-radius:999px;${lm.style}">${lm.text}</span>`;

      const gwPillStyle = (st) => {
        if (st === 'ok') return 'color:#047857;background:#ecfdf5;border:1px solid #bbf7d0;';
        if (st === 'warn') return 'color:#b45309;background:#fffbeb;border:1px solid #fde68a;';
        if (st === 'err') return 'color:#b91c1c;background:#fef2f2;border:1px solid #fecaca;';
        return 'color:#64748b;background:#f8fafc;border:1px solid #e2e8f0;';
      };
      const gwList = [
        ['aistudio2api', 'AIStudio', a.sync_aistudio2api],
        ['gemini2api', 'Gemini', a.sync_gemini2api],
        ['flow2api', 'Flow2API', a.sync_flow2api],
        ['flowmusic2api', 'FlowMusic', a.sync_flowmusic2api],
        ['vids2api', 'Vids2API', a.sync_vids2api !== false],
      ];
      const gws = a.gateways || {};
      const gwPillsHtml = gwList.map(([sid, label, enabled]) => {
        const g = gws[sid] || { state: 'offline', label: '未知' };
        const opacity = enabled ? '1' : '0.45';
        return `<span style="font-size:11px;padding:2px 7px;border-radius:6px;opacity:${opacity};${gwPillStyle(g.state)}">${label}: ${escapeHtml(g.label || g.state)}</span>`;
      }).join('');

      const msgColor = a.live_status === 'ok'
        ? '#64748b'
        : (a.last_status === 'err' ? '#b91c1c' : (a.last_status === 'warn' ? '#b45309' : '#64748b'));
      return `
        <div class="account-sync-card" data-account-email="${em}" style="border:1px solid #e2e8f0;border-radius:10px;padding:10px 12px;background:#fff;display:flex;flex-direction:column;gap:8px;">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
            <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
              <strong style="font-size:13px;">${em}</strong>
              ${tierTag}${liveTag}${profTag}${openTag}${cdTag}${pausedTag}
            </div>
            <div style="display:flex;align-items:center;gap:6px;">
              <button class="btn btn-sm btn-account-login" type="button" onclick="openSyncLogin(${jsEm})">登录</button>
              <button class="btn btn-sm btn-primary" type="button" onclick="runSyncAccount(${jsEm}, this)">同步</button>
              <button class="btn btn-sm btn-danger" type="button" onclick="deleteSyncAccount(${jsEm})">删除</button>
            </div>
          </div>
          <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
            ${gwPillsHtml}
          </div>
          <div style="display:flex;align-items:center;gap:12px;flex-wrap:wrap;font-size:12px;color:#334155;">
            <label style="display:flex;align-items:center;gap:4px;cursor:pointer;"><input type="checkbox" ${a.sync_aistudio2api ? 'checked' : ''} onchange="updateSyncFlag(${jsEm}, 'sync_aistudio2api', this.checked)"> AIStudio2API</label>
            <label style="display:flex;align-items:center;gap:4px;cursor:pointer;"><input type="checkbox" ${a.sync_gemini2api ? 'checked' : ''} onchange="updateSyncFlag(${jsEm}, 'sync_gemini2api', this.checked)"> Gemini2API</label>
            <label style="display:flex;align-items:center;gap:4px;cursor:pointer;"><input type="checkbox" ${a.sync_flow2api ? 'checked' : ''} onchange="updateSyncFlag(${jsEm}, 'sync_flow2api', this.checked)"> Flow2API</label>
            <label style="display:flex;align-items:center;gap:4px;cursor:pointer;"><input type="checkbox" ${a.sync_flowmusic2api ? 'checked' : ''} onchange="updateSyncFlag(${jsEm}, 'sync_flowmusic2api', this.checked)"> FlowMusic2API</label>
            <label style="display:flex;align-items:center;gap:4px;cursor:pointer;"><input type="checkbox" ${a.sync_vids2api !== false ? 'checked' : ''} onchange="updateSyncFlag(${jsEm}, 'sync_vids2api', this.checked)"> Vids2API</label>
            <label style="display:flex;align-items:center;gap:4px;cursor:pointer;color:#0f766e;"><input type="checkbox" ${a.auto_heal ? 'checked' : ''} onchange="updateSyncFlag(${jsEm}, 'auto_heal', this.checked)"> 失效后台自动续登</label>
            ${a.proxy_url ? `<span style="color:#64748b;">代理: ${escapeHtml(a.proxy_url)}</span>` : ''}
          </div>
          <div style="font-size:12px;color:${msgColor};line-height:1.5;word-break:break-word;overflow-wrap:anywhere;">
            <span>最近同步 [${escapeHtml(syncTime)}]</span> ${escapeHtml(a.last_message || '就绪')}
          </div>
        </div>
      `;
    }).join('');

    focusPendingAccount(box, list);
  }

  function focusPendingAccount(box, list) {
    if (pendingAccountFocus && typeof box.querySelectorAll === 'function') {
      const target = pendingAccountFocus;
      pendingAccountFocus = null;
      const cards = Array.from(box.querySelectorAll('.account-sync-card'));
      let matchedEmail = '';
      if (target.email) {
        const lower = String(target.email).toLowerCase();
        const hit = list.find((a) => String(a.email || '').toLowerCase() === lower);
        if (hit) matchedEmail = hit.email;
      }
      if (!matchedEmail && target.serviceId) {
        const hit = list.find((a) => {
          const g = (a.gateways || {})[target.serviceId];
          return g && (g.state === 'err' || g.state === 'warn');
        }) || list.find((a) => a.live_status === 'err' || a.live_status === 'warn');
        if (hit) matchedEmail = hit.email;
      }
      const card = matchedEmail
        ? cards.find((el) => (el.dataset && el.dataset.accountEmail === matchedEmail) || (typeof el.getAttribute === 'function' && el.getAttribute('data-account-email') === matchedEmail))
        : cards[0];
      if (card) {
        card.classList.add('account-card-highlight');
        if (typeof card.scrollIntoView === 'function') {
          try { card.scrollIntoView({ block: 'nearest', behavior: 'smooth' }); } catch (_) {}
        }
        const loginBtn = typeof card.querySelector === 'function' ? card.querySelector('.btn-account-login') : null;
        safeFocus(loginBtn);
      }
    }
  }

  async function refreshAccountSyncStateQuiet() {
    if (!document.getElementById('accountSyncModal').classList.contains('show')) {
      clearInterval(window._accountSyncLiveTimer);
      return;
    }
    try {
      const r = await fetch('/api/account-sync');
      const d = await r.json();
      if (d.ok && d.state) renderAccountSyncState(d.state);
    } catch (e) {}
  }

  async function openAccountSyncModal(opts = {}) {
    pendingAccountFocus = (opts && (opts.focusServiceId || opts.focusEmail))
      ? { serviceId: opts.focusServiceId || '', email: opts.focusEmail || '' }
      : null;
    openModalDialog('accountSyncModal', { focusFirstField: !pendingAccountFocus });
    document.getElementById('accountSyncList').innerHTML = '<div style="color:#64748b;font-size:12px;">正在加载账号列表...</div>';
    try {
      const r = await fetch('/api/account-sync');
      const d = await r.json();
      if (d.ok) renderAccountSyncState(d.state);
      else toast('加载账号列表失败', false);
    } catch (e) {
      toast('加载账号列表异常: ' + e, false);
    }
    clearInterval(window._accountSyncLiveTimer);
    window._accountSyncLiveTimer = setInterval(refreshAccountSyncStateQuiet, 5000);
  }

  async function addSyncAccount() {
    const email = document.getElementById('asNewEmail').value.trim();
    if (!email || !email.includes('@')) { toast('请输入有效的 Google 邮箱', false); return; }
    const d = await postJson('/api/account-sync/save', {
      email,
      proxy_url: document.getElementById('asNewProxy').value.trim(),
      sync_aistudio2api: document.getElementById('asNewAIStudio').checked,
      sync_gemini2api: document.getElementById('asNewGemini').checked,
      sync_flow2api: document.getElementById('asNewFlow2').checked,
      sync_flowmusic2api: document.getElementById('asNewFlowMusic').checked,
      sync_vids2api: document.getElementById('asNewVids') ? document.getElementById('asNewVids').checked : true,
      auto_heal: document.getElementById('asNewAutoHeal').checked,
    });
    toast(d.message || (d.ok ? '已添加' : '添加失败'), d.ok);
    if (d.ok) {
      document.getElementById('asNewEmail').value = '';
      document.getElementById('asNewProxy').value = '';
    }
    if (d.state) renderAccountSyncState(d.state);
  }

  async function updateSyncFlag(email, field, val) {
    const payload = { email };
    payload[field] = val;
    const d = await postJson('/api/account-sync/save', payload);
    if (!d.ok) toast(d.message || '更新失败', false);
    if (d.state) renderAccountSyncState(d.state);
  }

  async function openSyncLogin(email) {
    const d = await postJson('/api/account-sync/login', { email });
    toast(d.message || (d.ok ? '已打开浏览器' : '启动失败'), d.ok);
    if (d.state) renderAccountSyncState(d.state);
  }

  async function runSyncAccount(email, btn) {
    const oldText = btn ? btn.textContent : '';
    if (btn) { btn.disabled = true; btn.textContent = '⏳ 同步中...'; }
    mutatingCount++;
    try {
      const d = await postJson('/api/account-sync/sync', { email });
      toast(d.message || (d.ok ? '同步完成' : '同步失败'), d.ok);
      if (d.state) renderAccountSyncState(d.state);
      if (d.status) applyState(d.status);
    } catch (e) {
      toast('同步异常: ' + e, false);
    } finally {
      mutatingCount = Math.max(0, mutatingCount - 1);
      if (btn) { btn.disabled = false; btn.textContent = oldText; }
    }
  }

  async function runSyncAllAccounts() {
    const d = await postJson('/api/account-sync/sync-all', {});
    toast(d.message || (d.ok ? '已启动批量同步' : '启动失败'), d.ok);
    if (d.state) renderAccountSyncState(d.state);
    if (d.ok) {
      clearInterval(window._syncAllTimer);
      window._syncAllTimer = setInterval(async () => {
        if (!document.getElementById('accountSyncModal').classList.contains('show')) {
          clearInterval(window._syncAllTimer);
          return;
        }
        try {
          const r = await fetch('/api/account-sync');
          const res = await r.json();
          if (res.ok && res.state) {
            renderAccountSyncState(res.state);
            if (!res.state.healing) {
              clearInterval(window._syncAllTimer);
              pollStatus();
              toast('全部账号串行同步已完成', true);
            }
          }
        } catch (e) {}
      }, 2500);
    }
  }

  async function deleteSyncAccount(email) {
    if (!confirm(`确定移除账号 ${email} 的同步管理吗？（不会删除上游网关里已有的账号）`)) return;
    const d = await postJson('/api/account-sync/delete', { email, remove_profile: false });
    toast(d.message || '已移除', d.ok);
    if (d.state) renderAccountSyncState(d.state);
  }

  let currentColabEmail = '';

  function getSelectedColabEmail() {
    const sel = document.getElementById('colabAccountSelect');
    return (sel && sel.value) || currentColabEmail || '';
  }

  function renderColabModal(c) {
    if (!c) return;
    const sel = document.getElementById('colabAccountSelect');
    const accs = c.accounts || [];
    if (sel && accs.length) {
      const target = c.active_email || currentColabEmail || accs[0].email;
      currentColabEmail = target;
      sel.innerHTML = accs.map(a => {
        const tag = a.authenticated ? `✅ ${a.compute_units || '已授权'}` : '未授权';
        return `<option value="${escapeHtml(a.email)}" ${a.email === target ? 'selected' : ''}>${escapeHtml(a.email)} (${escapeHtml(tag)})</option>`;
      }).join('');
    }
    const curAcc = accs.find(a => a.email === currentColabEmail) || {};
    document.getElementById('colabModalSummary').textContent = `${c.version ? c.version + ' · ' : ''}${curAcc.summary || c.summary || '未知'}`;
    const usageText = curAcc.usage_text || c.usage_text || '当前账号尚未授权或未查询，请先点「授权当前账号」或「刷新额度」';
    const sessText = curAcc.sessions_text || c.sessions_text || '无活跃会话（0 计算单元消耗）';
    document.getElementById('colabUsageOut').textContent = usageText;
    document.getElementById('colabSessionsOut').textContent = sessText;
    const cuEl = document.getElementById('colabMetricCu');
    const rateEl = document.getElementById('colabMetricRate');
    const sessEl = document.getElementById('colabMetricSess');
    if (cuEl) cuEl.textContent = curAcc.compute_units || (curAcc.authenticated ? '0.00 CU' : '未授权');
    if (rateEl) {
      const mRate = String(usageText).match(/Usage rate:\s*([^\r\n]+)/i);
      rateEl.textContent = mRate ? mRate[1].trim() : '0.00/hr';
    }
    if (sessEl) sessEl.textContent = String(curAcc.active_sessions || 0);
    onColabGpuChange();
    const authBox = document.getElementById('colabAuthBox');
    if (c.logging_in || !curAcc.authenticated) {
      authBox.style.display = 'flex';
      const link = document.getElementById('colabAuthLink');
      if (c.auth_url) {
        link.onclick = (e) => { e.preventDefault(); openUrl(c.auth_url); };
      } else {
        link.onclick = (e) => { e.preventDefault(); triggerColabLogin(); };
      }
    } else {
      authBox.style.display = 'none';
    }
  }

  async function onColabAccountChange() {
    currentColabEmail = getSelectedColabEmail();
    await refreshColabModal(true);
  }

  async function installColabCli(btn) {
    if (btn) { btn.disabled = true; btn.textContent = '⏳ 安装中...'; }
    toast('正在一键安装 google-colab-cli，请稍候约 20~40 秒...');
    try {
      const d = await postJson('/api/colab/install', {});
      toast(d.message || (d.ok ? '安装成功' : '安装失败'), !!d.ok);
      pollStatus();
    } catch (e) {
      toast('安装请求异常: ' + e, false);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = '⬇ 一键安装'; }
    }
  }

  async function openColabModal() {
    openModalDialog('colabModal');
    await refreshColabModal(true);
  }

  async function refreshColabModal(force = true) {
    try {
      const em = encodeURIComponent(getSelectedColabEmail());
      const r = await fetch(`/api/colab/status?refresh=${force ? '1' : '0'}&email=${em}`);
      const d = await r.json();
      if (d.ok && d.colab) {
        renderColabModal(d.colab);
        pollStatus();
      }
    } catch (e) {
      toast('读取 Colab 状态失败: ' + e, false);
    }
  }

  async function refreshColabQuick() {
    toast('正在查询 Colab 计算单元与会话...', true);
    await refreshColabModal(true);
    toast('Colab 状态已刷新', true);
  }

  async function triggerColabLogin() {
    openModalDialog('colabModal');
    const em = getSelectedColabEmail();
    const d = await postJson('/api/colab/login', { email: em });
    toast(d.message || '已触发授权', d.ok);
    if (d.colab) renderColabModal(d.colab);
    if (d.auth_url) {
      document.getElementById('colabAuthBox').style.display = 'flex';
      const link = document.getElementById('colabAuthLink');
      link.onclick = (e) => { e.preventDefault(); openUrl(d.auth_url); };
      safeFocus(document.getElementById('colabAuthCodeInput'));
    }
    pollStatus();
  }

  async function submitColabAuthCode() {
    const input = document.getElementById('colabAuthCodeInput');
    const btn = document.getElementById('btnSubmitColabCode');
    const code = input.value.trim();
    const em = getSelectedColabEmail();
    if (!code) { toast('请先粘贴 Google 授权码', false); return; }
    btn.disabled = true;
    btn.textContent = '⏳ 验证中...';
    try {
      const d = await postJson('/api/colab/auth-code', { code, email: em });
      toast(d.message || (d.ok ? '授权成功' : '授权失败'), d.ok);
      if (d.ok) {
        input.value = '';
        document.getElementById('colabAuthBox').style.display = 'none';
      }
      if (d.colab) renderColabModal(d.colab);
      pollStatus();
    } catch (e) {
      toast('提交异常: ' + e, false);
    } finally {
      btn.disabled = false;
      btn.textContent = '✅ 提交授权码';
    }
  }

  async function logoutColab() {
    const em = getSelectedColabEmail();
    if (!confirm(`确定移除 ${em} 的 Colab 授权凭证吗？`)) return;
    const d = await postJson('/api/colab/logout', { email: em });
    toast(d.message || '已移除', d.ok);
    if (d.colab) renderColabModal(d.colab);
    pollStatus();
  }

  async function stopAllColabSessions() {
    const em = getSelectedColabEmail();
    const d = await postJson('/api/colab/stop-all', { email: em });
    toast(d.message || '已发送释放指令', d.ok);
    if (d.colab) renderColabModal(d.colab);
    pollStatus();
  }

  async function runColabScript() {
    const btn = document.getElementById('btnRunColabScript');
    const outBox = document.getElementById('colabRunOut');
    const code = document.getElementById('colabScriptInput').value;
    const gpu = document.getElementById('colabGpuSelect').value;
    const em = getSelectedColabEmail();
    btn.disabled = true;
    btn.textContent = '⏳ 分配 GPU 并运行中...';
    outBox.style.display = 'block';
    outBox.style.color = '#cbd5e1';
    outBox.textContent = `正在使用 ${em} 申请 Colab ${gpu} 实例并执行脚本（首次约 20~60 秒，跑完自动释放）...`;
    try {
      const d = await postJson('/api/colab/run', { code, gpu, timeout: 180, email: em });
      outBox.style.color = d.ok ? '#a7f3d0' : '#fca5a5';
      outBox.textContent = d.ok
        ? `✅ 执行成功（账号 ${d.email || em}，耗时 ${d.elapsed_sec}s，VM 已自动释放）\n\n${d.output || '(无输出)'}`
        : `❌ 执行失败: ${d.error || '未知错误'}\n\n${d.output || ''}`;
      toast(d.ok ? `Colab ${gpu} 运行完成并已释放 VM` : 'Colab 运行失败', d.ok);
      refreshColabModal(true);
    } catch (e) {
      outBox.style.color = '#fca5a5';
      outBox.textContent = '请求异常: ' + e;
    } finally {
      btn.disabled = false;
      btn.textContent = '运行脚本';
    }
  }

  async function openPreflightModal() {
    openModalDialog('preflightModal');
    await refreshPreflight();
  }

  async function refreshPreflight(silent = false) {
    const body = document.getElementById('preflightBody');
    if (!silent && body) body.innerHTML = '<div style="color:#475569;">正在检测运行环境...</div>';
    try {
      const r = await fetch('/api/preflight');
      const d = await r.json();
      lastPreflightData = d;
      const errCnt = (d.summary && d.summary.error) || 0;
      const warnCnt = (d.summary && d.summary.warn) || 0;
      const btnText = document.getElementById('btnPreflightText');
      const btn = document.getElementById('btnPreflight');
      const labelText = errCnt > 0 ? `自检 (${errCnt}异常)` : (warnCnt > 0 ? `自检 (${warnCnt}提示)` : '自检');
      if (btnText) btnText.textContent = labelText;
      else if (btn) btn.textContent = labelText;
      renderIssuesUi();
      if (!body) return;
      const iconMap = { pass: '✅', warn: '⚠️', error: '❌' };
      const bgMap = { pass: '#f0fdf4', warn: '#fffbeb', error: '#fef2f2' };
      const bdMap = { pass: '#bbf7d0', warn: '#fde68a', error: '#fecaca' };
      const rows = (d.checks || []).map(c => `
        <div style="padding:10px 12px;border-radius:8px;background:${bgMap[c.status] || '#f8fafc'};border:1px solid ${bdMap[c.status] || '#e2e8f0'};">
          <div style="font-weight:600;color:#0f172a;">${iconMap[c.status] || '•'} ${escapeHtml(c.name)}</div>
          <div style="color:#334155;margin-top:3px;">${escapeHtml(c.detail)}</div>
          ${c.hint ? `<div style="color:#475569;margin-top:4px;font-size:12px;">💡 ${escapeHtml(c.hint)}</div>` : ''}
        </div>
      `).join('');
      body.innerHTML = `
        <div style="display:flex;justify-content:space-between;color:#475569;font-size:12px;">
          <span>通过 ${(d.summary && d.summary.pass) || 0} · 提示 ${warnCnt} · 异常 ${errCnt}</span>
          <span>检测时间：${escapeHtml(d.checked_at || '')}</span>
        </div>
        ${rows}
      `;
    } catch (e) {
      if (!silent && body) body.innerHTML = `<div style="color:#dc2626;">自检请求失败：${escapeHtml(String(e))}</div>`;
    }
  }

  function closeModal(id, opts = {}) {
    if (!id) return false;
    if (id === 'v1Overlay') {
      closeV1Gateway(opts);
      return true;
    }
    const force = !!(opts && opts.force);
    if (!force && id === 'alertSettingsModal' && isModalOpen('alertSettingsModal') && isAlertSettingsDirty()) {
      pendingUnsavedModalId = 'alertSettingsModal';
      openModalDialog('unsavedConfirmModal', { initialFocus: 'btnUnsavedKeepEditing' });
      return false;
    }
    if (!force && id === 'adminAuthModal' && isModalOpen('adminAuthModal') && isAdminAuthDirty()) {
      pendingUnsavedModalId = 'adminAuthModal';
      openModalDialog('unsavedConfirmModal', { initialFocus: 'btnUnsavedKeepEditing' });
      return false;
    }
    if (id === 'alertSettingsModal') alertSettingsSnapshot = null;
    if (id === 'adminAuthModal') adminAuthSnapshot = null;
    removeModalFromStack(id, opts);
    return true;
  }

  pollStatus();
  refreshPreflight(true);
  setInterval(() => pollStatus(), STATUS_POLL_MS);

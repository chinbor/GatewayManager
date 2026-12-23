let stateData = null;
  let lastSeq = -1;
  let mutatingCount = 0;
  let currentLogServiceId = 'flow2api';
  let collapsedGroups = {};
  try {
    collapsedGroups = JSON.parse(localStorage.getItem('gm_collapsed_groups') || '{}') || {};
  } catch (e) { collapsedGroups = {}; }

  function toggleGroupCollapse(groupKey) {
    collapsedGroups[groupKey] = !collapsedGroups[groupKey];
    try { localStorage.setItem('gm_collapsed_groups', JSON.stringify(collapsedGroups)); } catch (e) {}
    if (stateData) applyState(stateData, true);
  }

  // 测试台状态
  let currentTestServiceId = '';
  let allModels = [];
  let modelCounts = { all: 0, text: 0, image: 0, video: 0, music: 0, audio: 0 };
  let currentCategory = 'all';
  let refImagesDataUrls = [];

  function toast(msg, ok) {
    const el = document.getElementById('toast');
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

  function applyState(d, forceRender = false) {
    if (!d) return;
    if (!forceRender && mutatingCount > 0) return;
    stateData = d;
    lastSeq = d.seq;

    const svcs = d.services || [];
    const totalMem = svcs.reduce((acc, s) => acc + (s.running ? (s.mem_mb || 0) : 0), 0).toFixed(1);
    const okServices = svcs.filter(s => (s.account || {}).state === 'ok').length;

    // 顶部与 KPI 卡片更新
    document.getElementById('statPill').textContent = `${d.running_count} / ${d.total_count} 运行中`;
    const batchBtn = document.getElementById('btnBatchToggle');
    if (batchBtn) {
      const allRunning = d.running_count >= d.total_count && d.total_count > 0;
      batchBtn.className = allRunning ? 'btn btn-danger' : 'btn btn-success';
      batchBtn.textContent = allRunning
        ? '⏹ 全部停止'
        : (d.running_count === 0 ? '▶ 全部启动' : `▶ 启动全部 (${d.running_count}/${d.total_count})`);
    }
    const swAll = document.getElementById('swAllAutostart');
    if (swAll) swAll.classList.toggle('on', !!d.all_autostart);
    const swMgr = document.getElementById('swMgrAutostart');
    if (swMgr) swMgr.classList.toggle('on', !!d.manager_autostart);
    const swWd = document.getElementById('swWatchdog');
    if (swWd) swWd.classList.toggle('on', d.watchdog_enabled !== false);

    const logBtn = document.getElementById('btnTrimLogs');
    if (logBtn) logBtn.textContent = `🧹 日志 (${d.total_log_mb || 0}M)`;

    const kpiOnlineEl = document.getElementById('kpiOnline');
    if (kpiOnlineEl) kpiOnlineEl.textContent = `${d.running_count} / ${d.total_count} 网关在线`;
    const kpiMemEl = document.getElementById('kpiMem');
    if (kpiMemEl) kpiMemEl.textContent = `${totalMem} MB`;
    const kpiAccEl = document.getElementById('kpiAccounts');
    if (kpiAccEl) kpiAccEl.textContent = `${okServices} / ${d.total_count} 网关凭证健康`;
    const obBanner = document.getElementById('onboardingBanner');
    if (obBanner && !window._onboardingForcePreview) {
      let dismissed = false;
      try { dismissed = localStorage.getItem('gm_onboarding_dismissed') === '1'; } catch (e) {}
      obBanner.style.display = (okServices === 0 && !dismissed) ? 'flex' : 'none';
    }
    const f2Acc = (svcs.find(s => s.id === 'flow2api') || {}).account || {};
    const fmAcc = (svcs.find(s => s.id === 'flowmusic2api') || {}).account || {};
    const colab = d.colab || {};
    const f2Pts = typeof f2Acc.credits === 'number' ? `${f2Acc.credits}分` : '--';
    const fmPts = typeof fmAcc.credits === 'number' ? `${fmAcc.credits}分` : '--';
    const cuTxt = colab.total_cu_text ? ` · Colab ${colab.total_cu_text}` : '';
    const kpiCreditsEl = document.getElementById('kpiCredits');
    if (kpiCreditsEl) kpiCreditsEl.textContent = `Flow ${f2Pts} · Music ${fmPts}${cuTxt}`;
    const kpiWdEl = document.getElementById('kpiWatchdog');
    if (kpiWdEl) {
      kpiWdEl.textContent = d.watchdog_enabled !== false
        ? `守护开启 · 自愈 ${d.total_watchdog_restarts || 0} 次`
        : '崩溃自愈已关闭';
    }
    const kpiAutoEl = document.getElementById('kpiAutostart');
    if (kpiAutoEl) kpiAutoEl.textContent = `开机自启：${d.autostart_count || 0} / ${d.total_count} 个网关已开启`;
    const kpiModelsEl = document.getElementById('kpiModels');
    if (kpiModelsEl) {
      kpiModelsEl.textContent = d.model_total > 0 ? `${d.model_total} 个可用` : '统计中...';
    }
    const cats = d.models_by_category || {};
    const catSummary = Object.keys(cats).length
      ? `文${cats.text || 0}/图${cats.image || 0}/视${cats.video || 0}/音${(cats.music || 0) + (cats.audio || 0)}`
      : '文/图/视频/音乐';
    const kpiLogEl = document.getElementById('kpiLogSize');
    if (kpiLogEl) kpiLogEl.textContent = `${catSummary} · 日志共 ${d.total_log_mb || 0} MB`;
    const lastRefEl = document.getElementById('lastRefreshTime');
    if (lastRefEl) lastRefEl.textContent = `更新于 ${d.timestamp || ''}`;

    // 主表格按体系分组渲染：Gemini (AIStudio / Gemini / FlowMusic / Flow / Colab) 与 Muse (Muse2API)
    const renderColabRow = () => {
      const cState = colab.state || 'off';
      const cTagCls = cState === 'ok' ? 'tag-on' : (cState === 'warn' ? 'tag-warn' : 'tag-off');
      const runTag = !colab.installed
        ? `<span class="tag tag-off"><span class="dot dot-off"></span>未安装</span>`
        : (colab.active_sessions > 0
            ? `<span class="tag tag-on"><span class="dot dot-on"></span>${colab.active_sessions} 个GPU会话</span>`
            : `<span class="tag tag-off"><span class="dot dot-off"></span>空闲 · 0消耗</span>`);
      const cTitle = escapeHtml([colab.summary || '', colab.detail || ''].filter(Boolean).join('\n'));
      return `
        <tr>
          <td style="padding-left:22px;">
            <div class="svc-name">Google Colab</div>
            <div class="svc-desc">云端 GPU/TPU 算力 (按需跑模型)</div>
          </td>
          <td><span class="port-badge">CLI</span></td>
          <td>${runTag}</td>
          <td><span class="tag tag-ellipsis ${cTagCls}" title="${cTitle}">${escapeHtml(colab.summary || '未授权')}</span></td>
          <td><div class="ver-box"><span class="tag tag-off">按需 GPU · 开源算力</span></div></td>
          <td><span style="font-size:11px;color:#94a3b8;">按需启停</span></td>
          <td>
            <div class="row-actions">
              ${!colab.installed
                ? `<button class="btn btn-sm btn-success" onclick="installColabCli(this)">⬇ 一键安装</button>`
                : (colab.authenticated
                    ? `<button class="btn btn-sm" onclick="refreshColabQuick()">刷新</button>`
                    : `<button class="btn btn-sm btn-success" onclick="triggerColabLogin()">登录</button>`)
              }
              <button class="btn btn-sm btn-primary" onclick="openColabModal()">⚡ 算力台</button>
              ${colab.active_sessions > 0 ? `<button class="btn btn-sm btn-danger" onclick="stopAllColabSessions()">释放</button>` : ''}
            </div>
          </td>
        </tr>
      `;
    };

    const SERVICE_GROUPS = [
      {
        key: 'gemini',
        title: 'Gemini',
        subtitle: 'Google 生态 · AIStudio / Gemini / FlowMusic / Flow / Vids / Colab',
        ids: ['aistudio2api', 'gemini2api', 'flowmusic2api', 'flow2api', 'vids2api'],
        extraRowsHtml: renderColabRow(),
        actionHtml: `<button class="btn btn-sm btn-primary" onclick="openAccountSyncModal()" title="统一导入与自动续登 Gemini 生态下 4 个网关的 Google 账号">🔑 账号托管</button>`,
      },
      {
        key: 'muse',
        title: 'Muse',
        subtitle: 'Muse AI 生态 · 独立账号与密钥',
        ids: ['muse2api'],
        extraRowsHtml: '',
        actionHtml: '',
      },
    ];

    const svcMap = Object.fromEntries(svcs.map(s => [s.id, s]));
    const renderServiceRow = (s) => {
      const isRun = s.running;
      const wdTag = s.watchdog_restarts ? ` · 自愈${s.watchdog_restarts}次` : '';
      let runHtml = '';
      if (s.pending) {
        runHtml = `<span class="tag tag-warn"><span class="dot dot-warn"></span>${s.pending}</span>`;
      } else if (isRun) {
        runHtml = `<span class="tag tag-on"><span class="dot dot-on"></span>运行中 · ${s.mem_mb}M${wdTag}</span>`;
      } else {
        runHtml = `<span class="tag tag-off"><span class="dot dot-off"></span>已停止${wdTag}</span>`;
      }

      const acc = s.account || {};
      const accCls = acc.state === 'ok' ? 'tag-on' : (acc.state === 'warn' ? 'tag-warn' : (acc.state === 'err' ? 'tag-err' : 'tag-off'));
      const accTitle = escapeHtml([acc.summary || '', acc.detail || ''].filter(Boolean).join('\n'));
      const accHtml = `<span class="tag tag-ellipsis ${accCls}" title="${accTitle}">${escapeHtml(acc.summary || '-')}</span>`;

      const GW_CAP_BADGE = {
        aistudio2api: { text: '免积分 · 文/图/视频/音乐/TTS', cls: 'tag-on' },
        gemini2api: { text: '免积分 · 文/深研/图/视频/音乐', cls: 'tag-on' },
        flowmusic2api: { text: '耗积分 · Lyria 音乐', cls: 'tag-warn' },
        flow2api: { text: '耗积分 · 高阶生图/视频/续写', cls: 'tag-warn' },
        vids2api: { text: '免打码 · 3~15s视频/生图/TTS', cls: 'tag-on' },
        muse2api: { text: '免积分 · 文/图/视频主力', cls: 'tag-on' },
      };
      const capMeta = GW_CAP_BADGE[s.id] || { text: '内置网关', cls: 'tag-off' };

      const pidTxt = s.pid ? `<span class="pid-txt">#${s.pid}</span>` : '';

      return `
        <tr>
          <td style="padding-left:22px;">
            <div class="svc-name">${s.name}</div>
            <div class="svc-desc">${s.desc}</div>
          </td>
          <td><span class="port-badge">:${s.port}</span>${pidTxt}</td>
          <td>${runHtml}</td>
          <td>${accHtml}</td>
          <td>
            <div class="ver-box">
              <span class="tag ${capMeta.cls}">${capMeta.text}</span>
            </div>
          </td>
          <td>
            <div class="switch ${s.autostart ? 'on' : ''}" onclick="toggleAutostart('${s.id}', ${!s.autostart})"></div>
          </td>
          <td>
            <div class="row-actions">
              ${isRun
                ? `<button class="btn btn-sm btn-danger" onclick="ctrlService('${s.id}', 'stop')">停止</button>
                   <button class="btn btn-sm" onclick="ctrlService('${s.id}', 'restart')">重启</button>`
                : `<button class="btn btn-sm btn-success" onclick="ctrlService('${s.id}', 'start')">启动</button>`
              }
              <button class="btn btn-sm" onclick="openUrl('${s.admin_url}')">后台</button>
              <button class="btn btn-sm btn-primary" onclick="openTestModal('${s.id}', '${s.name}')">测试</button>
              <button class="btn btn-sm" onclick="selectLogTab('${s.id}')">日志</button>
            </div>
          </td>
        </tr>
      `;
    };

    const tbody = document.getElementById('tbody');
    tbody.innerHTML = SERVICE_GROUPS.map(g => {
      const groupSvcs = g.ids.map(id => svcMap[id]).filter(Boolean);
      if (!groupSvcs.length && !g.extraRowsHtml) return '';
      const runCnt = groupSvcs.filter(s => s.running).length;
      const isCollapsed = !!collapsedGroups[g.key];
      const arrow = isCollapsed ? '▸' : '▾';
      const headerRow = `
        <tr style="background:#f8fafc;">
          <td colspan="7" style="padding:8px 14px;border-top:1px solid #e2e8f0;border-bottom:1px solid #e2e8f0;">
            <div style="display:flex;align-items:center;justify-content:space-between;gap:12px;">
              <div onclick="toggleGroupCollapse('${g.key}')" style="display:flex;align-items:center;gap:8px;cursor:pointer;user-select:none;" title="点击折叠或展开 ${g.title} 分组">
                <span style="font-size:13px;color:#475569;width:12px;display:inline-block;">${arrow}</span>
                <span style="font-weight:700;font-size:13px;color:#0f172a;">${g.title}</span>
                <span style="font-size:11px;color:#64748b;">${g.subtitle}</span>
                <span style="font-size:11px;color:#0f766e;background:#f0fdfa;border:1px solid #ccfbf1;padding:1px 7px;border-radius:999px;">${runCnt}/${groupSvcs.length} 在线</span>
              </div>
              <div style="display:flex;align-items:center;gap:6px;">${g.actionHtml}</div>
            </div>
          </td>
        </tr>
      `;
      if (isCollapsed) return headerRow;
      return headerRow + groupSvcs.map(renderServiceRow).join('') + (g.extraRowsHtml || '');
    }).join('');

    // 右下栏（已精简移除，仅在旧布局存在时兼容渲染）
    const inspector = document.getElementById('inspectorList');
    if (inspector) inspector.innerHTML = SERVICE_GROUPS.map(g => {
      const groupSvcs = g.ids.map(id => svcMap[id]).filter(Boolean);
      if (!groupSvcs.length) return '';
      const grpHead = `
        <div style="display:flex;align-items:center;justify-content:space-between;padding:4px 2px 2px;font-size:11px;font-weight:700;color:#475569;letter-spacing:0.3px;">
          <span>${g.title} 生态</span>
          ${g.key === 'gemini' ? `<a href="javascript:void(0)" onclick="openAccountSyncModal()" style="color:#2563eb;text-decoration:none;font-weight:600;">🔑 账号托管</a>` : ''}
        </div>
      `;
      const itemsHtml = groupSvcs.map(s => {
        const acc = s.account || {};
        const dotCls = acc.state === 'ok' ? 'dot-on' : (acc.state === 'warn' ? 'dot-warn' : 'dot-err');
        return `
          <div class="acc-item">
            <div class="acc-item-left">
              <div class="acc-item-title">
                <span class="dot ${dotCls}"></span>
                <span>${s.name}</span>
                <span style="color:#64748b;font-weight:500;">(${acc.summary || '-'})</span>
              </div>
              <div class="acc-item-emails" title="${escapeHtml(acc.detail || '')}">${escapeHtml(acc.detail || '暂无账号明细')}</div>
            </div>
            <button class="btn btn-sm" onclick="openTestModal('${s.id}', '${s.name}')">⚡ 测模型</button>
          </div>
        `;
      }).join('');
      return grpHead + itemsHtml;
    }).join('');
  }

  async function pollStatus() {
    if (mutatingCount > 0) return;
    try {
      const r = await fetch('/api/status');
      const d = await r.json();
      if (mutatingCount === 0) applyState(d);
    } catch (e) {}
  }

  async function selectLogTab(id) {
    currentLogServiceId = id;
    const tabs = document.querySelectorAll('#logTabs .log-tab');
    tabs.forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.sid === id);
    });
    await refreshEmbeddedLog();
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

  async function refreshEmbeddedLog() {
    try {
      const r = await fetch(`/api/logs?id=${encodeURIComponent(currentLogServiceId)}`);
      const d = await r.json();
      rawEmbeddedLog = d.text || '暂无日志';
      renderFilteredLog();
    } catch (e) {}
  }

  async function ctrlService(id, action) {
    mutatingCount++;
    try {
      const r = await postJson('/api/action', { id, action });
      if (r.status) applyState(r.status, true);
      toast(r.message || '指令已发送');
    } finally {
      mutatingCount--;
    }
  }

  async function toggleAllRunning() {
    const allRunning = stateData && stateData.running_count >= stateData.total_count && stateData.total_count > 0;
    await batchRun(allRunning ? 'stop_all' : 'start_all');
  }

  async function batchRun(action) {
    mutatingCount++;
    try {
      const r = await postJson('/api/batch', { action });
      if (r.status) applyState(r.status, true);
      toast(r.message || '批量指令已发送');
    } finally {
      mutatingCount--;
    }
  }

  async function toggleAutostart(id, enable) {
    mutatingCount++;
    try {
      if (stateData && stateData.services) {
        const item = stateData.services.find(x => x.id === id);
        if (item) item.autostart = enable;
        stateData.all_autostart = stateData.services.every(x => x.autostart);
        applyState(stateData, true);
      }
      const r = await postJson('/api/autostart', { id, enable });
      if (r.status) applyState(r.status, true);
      toast(r.message || '自启状态已更新');
    } finally {
      mutatingCount--;
    }
  }

  async function toggleAllAutostart() {
    mutatingCount++;
    try {
      const targetEnable = !(stateData && stateData.all_autostart);
      if (stateData && stateData.services) {
        stateData.all_autostart = targetEnable;
        stateData.services.forEach(s => s.autostart = targetEnable);
        applyState(stateData, true);
      }
      const act = targetEnable ? 'enable_all_autostart' : 'disable_all_autostart';
      const r = await postJson('/api/batch', { action: act });
      if (r.status) applyState(r.status, true);
      toast(r.message || '已切换全部网关开机自启');
    } finally {
      mutatingCount--;
    }
  }

  async function toggleManagerAutostart() {
    mutatingCount++;
    try {
      const targetEnable = !(stateData && stateData.manager_autostart);
      if (stateData) {
        stateData.manager_autostart = targetEnable;
        applyState(stateData, true);
      }
      const r = await postJson('/api/autostart', { id: 'gateway_manager', enable: targetEnable });
      if (r.status) applyState(r.status, true);
      toast(r.message || '已更新管家自启状态');
    } finally {
      mutatingCount--;
    }
  }

  async function toggleWatchdog() {
    mutatingCount++;
    try {
      const targetEnable = !(stateData && stateData.watchdog_enabled !== false);
      if (stateData) {
        stateData.watchdog_enabled = targetEnable;
        applyState(stateData, true);
      }
      const r = await postJson('/api/settings', { watchdog_enabled: targetEnable });
      if (r.status) applyState(r.status, true);
      toast(targetEnable ? '已开启崩溃自愈守护 (Watchdog)' : '已关闭崩溃自愈守护');
    } finally {
      mutatingCount--;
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
      btn.textContent = '🔍 过期巡检';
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
      btn.textContent = '🔄 检查更新';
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
  let v1Models = [];
  let v1CatFilter = 'all';

  const V1_CAT_LABEL = { text: '文本', image: '图片', video: '视频', music: '音乐', audio: '音频' };

  async function openV1Gateway() {
    document.getElementById('v1Overlay').classList.add('show');
    document.getElementById('v1BaseUrl').textContent = '加载中…';
    document.getElementById('v1ApiKey').textContent = '加载中…';
    await refreshV1Gateway();
  }

  function closeV1Gateway() {
    document.getElementById('v1Overlay').classList.remove('show');
  }

  function switchV1Tab(name) {
    document.querySelectorAll('.v1-tab').forEach((b) => {
      b.classList.toggle('active', b.dataset.tab === name);
    });
    document.querySelectorAll('.v1-panel').forEach((p) => p.classList.remove('active'));
    const map = { connect: 'v1PanelConnect', endpoints: 'v1PanelEndpoints', models: 'v1PanelModels', monitor: 'v1PanelMonitor' };
    const el = document.getElementById(map[name]);
    if (el) el.classList.add('active');
    if (name === 'monitor') refreshV1Monitor();
  }

  async function refreshV1Monitor() {
    try {
      const [sr, tr] = await Promise.all([
        fetch('/api/v1-gateway/stats').then((r) => r.json()),
        fetch('/api/v1-gateway/tasks').then((r) => r.json()),
      ]);
      const st = sr.stats || {};
      document.getElementById('v1StatTotal').textContent = st.total ?? 0;
      document.getElementById('v1StatRate').textContent = `${st.success_rate ?? 100}%`;
      document.getElementById('v1StatLatency').textContent = `${st.avg_latency_ms ?? 0}ms`;
      document.getElementById('v1StatActive').textContent = st.active_tasks ?? 0;

      const taskBox = document.getElementById('v1TaskList');
      const tasks = tr.tasks || [];
      if (!tasks.length) {
        taskBox.innerHTML = '<div style="font-size:12px;color:#94a3b8;padding:6px;">暂无异步任务记录</div>';
      } else {
        taskBox.innerHTML = tasks.slice(0, 20).map((t) => {
          const bCls = t.status === 'succeeded' ? 'v1-badge-ok' : (t.status === 'failed' || t.status === 'cancelled' ? 'v1-badge-err' : 'v1-badge-run');
          const canCancel = t.status === 'queued' || t.status === 'processing';
          return `
            <div class="v1-mon-row">
              <div class="v1-mon-meta">
                <span class="${bCls}">${escapeHtml(t.status)}</span>
                <span class="v1-badge-tag">${escapeHtml(t.kind || '')}</span>
                <strong>${escapeHtml(t.service || '')}/${escapeHtml(t.model || '')}</strong>
                <span style="color:#64748b;">${escapeHtml((t.prompt_preview || t.error || '').slice(0, 50))}</span>
              </div>
              <div>
                ${canCancel ? `<button class="btn btn-sm btn-danger" onclick="cancelV1Task('${escapeHtml(t.id)}')">取消</button>` : `<span style="color:#94a3b8;font-family:monospace;">${escapeHtml((t.id || '').slice(0, 8))}</span>`}
              </div>
            </div>
          `;
        }).join('');
      }

      const callBox = document.getElementById('v1RecentCalls');
      const calls = st.recent || [];
      if (!calls.length) {
        callBox.innerHTML = '<div style="font-size:12px;color:#94a3b8;padding:6px;">暂无 /v1 调用记录</div>';
      } else {
        callBox.innerHTML = calls.map((c) => {
          const bCls = c.ok ? 'v1-badge-ok' : 'v1-badge-err';
          const tags = [c.stream ? 'stream' : '', c.failover ? 'failover' : ''].filter(Boolean).map((x) => `<span class="v1-badge-tag">${x}</span>`).join('');
          return `
            <div class="v1-mon-row">
              <div class="v1-mon-meta">
                <span style="color:#64748b;font-family:monospace;">${escapeHtml(c.time || '')}</span>
                <span class="${bCls}">${c.ok ? 'OK' : c.status}</span>
                <span>${escapeHtml(c.endpoint || '')}</span>
                <strong>${escapeHtml(c.service || '-')}/${escapeHtml(c.model || '')}</strong>
                ${tags}
                ${c.error ? `<span style="color:#b91c1c;">${escapeHtml(c.error.slice(0, 60))}</span>` : ''}
              </div>
              <span style="color:#475569;font-family:monospace;white-space:nowrap;">${c.elapsed_ms ?? 0}ms</span>
            </div>
          `;
        }).join('');
      }
    } catch (e) {}
  }

  async function cancelV1Task(id) {
    const r = await postJson('/api/v1-gateway/tasks/cancel', { id });
    toast(r.message || (r.ok ? '已取消' : '取消失败'));
    refreshV1Monitor();
  }

  async function resetV1Stats() {
    const r = await postJson('/api/v1-gateway/stats/reset', {});
    toast(r.message || '统计已清零');
    refreshV1Monitor();
  }

  function openAlertSettingsModal() {
    const d = stateData || {};
    document.getElementById('cfgProxyUrl').value = d.proxy_url ?? '';
    const hint = document.getElementById('proxyDetectHint');
    if (hint) { hint.style.display = 'none'; hint.textContent = ''; }
    document.getElementById('cfgNotifyEnabled').checked = d.notify_enabled !== false;
    document.getElementById('cfgLowCreditWarn').value = d.low_credit_warn ?? 200;
    document.getElementById('cfgCookieExpireDays').value = d.cookie_expire_warn_days ?? 7;
    document.getElementById('cfgColabIdleStop').value = d.colab_idle_stop_minutes ?? 30;
    document.getElementById('alertSettingsModal').classList.add('show');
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
    toast(r.message || '设置已保存');
    closeModal('alertSettingsModal');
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

  function toggleOpsMenu(ev) {
    if (ev) ev.stopPropagation();
    const dd = document.getElementById('opsDropdown');
    if (dd) dd.classList.toggle('open');
  }

  function closeOpsMenu() {
    const dd = document.getElementById('opsDropdown');
    if (dd) dd.classList.remove('open');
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
    if (wrap && !wrap.contains(ev.target)) closeOpsMenu();
  });

  function onColabGpuChange() {
    const sel = document.getElementById('colabGpuSelect');
    const hint = document.getElementById('colabGpuHint');
    if (!sel || !hint) return;
    const v = String(sel.value || '').toUpperCase();
    hint.style.display = (v === 'A100' || v === 'L4' || v === 'H100') ? 'block' : 'none';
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
    const el = document.getElementById(id);
    if (!el) return;
    try {
      await navigator.clipboard.writeText(el.textContent.trim());
      toast('已复制');
    } catch (e) {
      toast('复制失败，请手动选中');
    }
  }

  async function copyV1Code(btn) {
    const pre = btn.parentElement.querySelector('code');
    if (!pre) return;
    try {
      await navigator.clipboard.writeText(pre.textContent);
      toast('命令已复制');
    } catch (e) {
      toast('复制失败，请手动选中');
    }
  }

  async function refreshV1Gateway() {
    try {
      const r = await fetch('/api/v1-gateway');
      const d = await r.json();
      v1Info = d.gateway || null;
    } catch (e) {
      toast('读取聚合网关信息失败');
      return;
    }
    if (!v1Info) return;

    const base = v1Info.openai_base_url;
    const key = v1Info.api_key;
    document.getElementById('v1BaseUrl').textContent = base;
    document.getElementById('v1ApiKey').textContent = key;
    document.getElementById('v1AuthState').textContent = v1Info.auth_required ? 'Bearer Key' : '本机免鉴权';
    document.getElementById('v1Concurrency').textContent = v1Info.max_concurrent + ' 个';
    document.getElementById('v1ModelTotal').textContent = v1Info.model_total + ' 个';

    renderV1Examples(base, key);
    renderV1Endpoints();
    await loadV1Models();
  }

  /** 按客户端类型给出可直接照抄的接入示例。 */
  function renderV1Examples(base, key) {
    const examples = [
      {
        title: 'Cursor / Cherry Studio / LobeChat 等客户端',
        desc: '在「自定义 OpenAI 服务商」里填这两项即可',
        lang: 'text',
        code: `Base URL：${base}
API Key： ${key}
模型名：  auto/chat-best（或具体模型 ID，见「可用模型」页）

Base URL 已包含 /v1，客户端只需填到这一层。`
      },
      {
        title: 'curl：列出所有模型（含能力分类与梯队）',
        desc: '确认 Key 可用、查看完整模型清单与能力画像',
        lang: 'bash',
        code: `curl ${base}/models \\
  -H "Authorization: Bearer ${key}"`
      },
      {
        title: 'curl：文本对话（智能选择旗舰模型）',
        desc: '同步返回，支持 auto/chat-best 或任意具体模型名',
        lang: 'bash',
        code: `curl ${base}/chat/completions \\
  -H "Authorization: Bearer ${key}" \\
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
  -H "Authorization: Bearer ${key}" \\
  -H "Content-Type: application/json" \\
  -d '{"model": "auto/image-best", "prompt": "一只橘猫"}'

# 2. 用返回的 id 轮询
curl ${base}/images/tasks/<任务id> \\
  -H "Authorization: Bearer ${key}"`
      },
      {
        title: 'curl：音乐 / 音频（异步任务）',
        desc: 'auto/music-best 自动优先免积分旗舰音乐模型',
        lang: 'bash',
        code: `curl ${base}/audio/tasks \\
  -H "Authorization: Bearer ${key}" \\
  -H "Content-Type: application/json" \\
  -d '{"model": "auto/music-best", "prompt": "calm lo-fi guitar"}'`
      },
    ];

    document.getElementById('v1Examples').innerHTML = examples.map((ex) => `
      <div class="v1-example">
        <div class="v1-example-head">
          <div class="v1-example-title">
            ${ex.title}
            <span class="v1-example-desc">${ex.desc}</span>
          </div>
          <button class="btn btn-sm" onclick="copyV1Code(this)">复制</button>
        </div>
        <div class="v1-example-body">
          <code class="v1-example-code">${escapeHtml(ex.code)}</code>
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

  async function loadV1Models() {
    try {
      const r = await fetch(`/v1/models`, {
        headers: { Authorization: `Bearer ${v1Info.api_key}` },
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
        ['auto', '⚡ auto/*'],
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
        ? '⚡ 智能场景路由（推荐接入方直接填，自动选最强 + 容灾切换）'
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
    const d = await postJson('/api/v1-gateway/key', { action: 'regenerate' });
    v1Info = d.gateway || null;
    await refreshV1Gateway();
    toast(d.message || '已重新生成');
  }


  async function openTestModal(id, name) {
    currentTestServiceId = id;
    refImagesDataUrls = [];
    renderRefImages();
    document.getElementById('testTitle').textContent = `多模态模型在线测试 — ${name}`;
    document.getElementById('testResult').innerHTML = '正在加载该网关支持的模型与分类...';
    document.getElementById('testModal').classList.add('show');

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
      btn.textContent = '🚀 发送测试请求';
    }
  }

  function renderAdminAuthState(st) {
    if (!st) return;
    document.getElementById('aaUsername').value = st.unified_username || 'admin';
    document.getElementById('aaPassword').value = '';
    document.getElementById('aaMuseKey').value = '';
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
  }

  async function openAdminAuthModal() {
    document.getElementById('adminAuthModal').classList.add('show');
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
      };
      const d = await postJson('/api/admin-auth', payload);
      toast(d.message || (d.ok ? '已保存' : '保存失败'), d.ok);
      if (d.state) renderAdminAuthState(d.state);
      if (d.status) applyState(d.status);
    } catch (e) {
      toast('保存失败: ' + e, false);
    } finally {
      mutatingCount = Math.max(0, mutatingCount - 1);
      btn.disabled = false;
      btn.textContent = '💾 保存并同步到各网关';
    }
  }

  function renderAccountSyncState(st) {
    const box = document.getElementById('accountSyncList');
    if (!st) return;
    const allBtn = document.getElementById('btnSyncAllAccounts');
    if (allBtn) {
      allBtn.disabled = !!st.healing;
      allBtn.textContent = st.healing ? '⏳ 批量同步中...' : '🔄 全部同步';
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
      const cdTag = a.cooldown_left_min > 0 ? `<span style="font-size:11px;color:#64748b;background:#f1f5f9;padding:1px 6px;border-radius:999px;">防风控冷却 ${a.cooldown_left_min}m</span>` : '';
      const pausedList = Array.isArray(a.heal_paused_targets) ? a.heal_paused_targets : [];
      const pausedTag = pausedList.length > 0
        ? `<span style="font-size:11px;color:#b91c1c;background:#fef2f2;border:1px solid #fecaca;padding:1px 6px;border-radius:999px;" title="连续自动续登失败已熔断暂停，请点「🌐 登录」人工重新认证">⚠️ 需人工重登: ${escapeHtml(pausedList.join(','))}</span>`
        : '';
      const profTag = a.profile_ready
        ? `<span style="font-size:11px;color:#0f766e;background:#f0fdfa;border:1px solid #ccfbf1;padding:1px 6px;border-radius:999px;">✅ 支持后台无窗续登</span>`
        : `<span style="font-size:11px;color:#b45309;background:#fffbeb;border:1px solid #fde68a;padding:1px 6px;border-radius:999px;">⚠️ 需先登录一次</span>`;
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
        <div style="border:1px solid #e2e8f0;border-radius:10px;padding:10px 12px;background:#fff;display:flex;flex-direction:column;gap:8px;">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
            <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
              <strong style="font-size:13px;">${em}</strong>
              ${tierTag}${liveTag}${profTag}${openTag}${cdTag}${pausedTag}
            </div>
            <div style="display:flex;align-items:center;gap:6px;">
              <button class="btn btn-sm" onclick="openSyncLogin(${jsEm})">🌐 登录</button>
              <button class="btn btn-sm btn-primary" onclick="runSyncAccount(${jsEm}, this)">🔄 同步</button>
              <button class="btn btn-sm btn-danger" onclick="deleteSyncAccount(${jsEm})">删除</button>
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
          <div style="font-size:11px;color:${msgColor};line-height:1.5;word-break:break-word;overflow-wrap:anywhere;">
            <span>最近同步 [${escapeHtml(syncTime)}]</span> ${escapeHtml(a.last_message || '就绪')}
          </div>
        </div>
      `;
    }).join('');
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

  async function openAccountSyncModal() {
    document.getElementById('accountSyncModal').classList.add('show');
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
    const usageText = curAcc.usage_text || c.usage_text || '当前账号尚未授权或未查询，请先点「🌐 授权当前账号」或「🔄 刷新额度」';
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
    document.getElementById('colabModal').classList.add('show');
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
    document.getElementById('colabModal').classList.add('show');
    const em = getSelectedColabEmail();
    const d = await postJson('/api/colab/login', { email: em });
    toast(d.message || '已触发授权', d.ok);
    if (d.colab) renderColabModal(d.colab);
    if (d.auth_url) {
      document.getElementById('colabAuthBox').style.display = 'flex';
      const link = document.getElementById('colabAuthLink');
      link.onclick = (e) => { e.preventDefault(); openUrl(d.auth_url); };
      document.getElementById('colabAuthCodeInput').focus();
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
      btn.textContent = '🚀 运行脚本';
    }
  }

  async function openPreflightModal() {
    document.getElementById('preflightModal').classList.add('show');
    await refreshPreflight();
  }

  async function refreshPreflight(silent = false) {
    const body = document.getElementById('preflightBody');
    if (!silent && body) body.innerHTML = '<div style="color:#64748b;">正在检测运行环境...</div>';
    try {
      const r = await fetch('/api/preflight');
      const d = await r.json();
      const btn = document.getElementById('btnPreflight');
      const errCnt = (d.summary && d.summary.error) || 0;
      const warnCnt = (d.summary && d.summary.warn) || 0;
      if (btn) {
        btn.textContent = errCnt > 0 ? `🧪 自检 (${errCnt}异常)` : (warnCnt > 0 ? `🧪 自检 (${warnCnt}提示)` : '🧪 自检');
      }
      if (!body) return;
      const iconMap = { pass: '✅', warn: '⚠️', error: '❌' };
      const bgMap = { pass: '#f0fdf4', warn: '#fffbeb', error: '#fef2f2' };
      const bdMap = { pass: '#bbf7d0', warn: '#fde68a', error: '#fecaca' };
      const rows = (d.checks || []).map(c => `
        <div style="padding:10px 12px;border-radius:8px;background:${bgMap[c.status] || '#f8fafc'};border:1px solid ${bdMap[c.status] || '#e2e8f0'};">
          <div style="font-weight:600;color:#0f172a;">${iconMap[c.status] || '•'} ${esc(c.name)}</div>
          <div style="color:#334155;margin-top:3px;">${esc(c.detail)}</div>
          ${c.hint ? `<div style="color:#64748b;margin-top:4px;font-size:11.5px;">💡 ${esc(c.hint)}</div>` : ''}
        </div>
      `).join('');
      body.innerHTML = `
        <div style="display:flex;justify-content:space-between;color:#475569;font-size:12px;">
          <span>通过 ${(d.summary && d.summary.pass) || 0} · 提示 ${warnCnt} · 异常 ${errCnt}</span>
          <span>检测时间：${esc(d.checked_at || '')}</span>
        </div>
        ${rows}
      `;
    } catch (e) {
      if (!silent && body) body.innerHTML = `<div style="color:#dc2626;">自检请求失败：${esc(String(e))}</div>`;
    }
  }

  function closeModal(id) {
    document.getElementById(id).classList.remove('show');
  }

  pollStatus();
  refreshEmbeddedLog();
  refreshPreflight(true);
  setInterval(pollStatus, 1800);
  setInterval(refreshEmbeddedLog, 4000);

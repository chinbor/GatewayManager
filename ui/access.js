/* PrismGate 第三批前端模块：新手接入（状态/跳过/只读验证）与账号/算力（按网关同步/局部重试/Colab三态与释放前确认）
 * 设计约束：
 * 1. 独立 IIFE 作用域，仅暴露 window.PrismGateAccess，不污染全局命名空间；
 * 2. 不做全域 MutationObserver，不劫持 window.fetch；
 * 3. 提供显式函数接入点供 app.js 直接调用，并附带轻量幂等兼容桥接，作为普通 <script> 放于 app.js 之后即可生效；
 * 4. 只读验证严禁发起任何生成请求，严禁将真实 API Key 写入 DOM / dataset / console。
 */
(function (global) {
  'use strict';

  const SKIP_STORAGE_KEY = 'prismgate_onboarding_skips_v1';
  const GOOGLE_GW_IDS = ['aistudio2api', 'gemini2api', 'flow2api', 'flowmusic2api', 'vids2api'];
  const GW_META = [
    { id: 'aistudio2api', label: 'AIStudio2API', short: 'AIStudio', flag: 'sync_aistudio2api' },
    { id: 'gemini2api', label: 'Gemini2API', short: 'Gemini', flag: 'sync_gemini2api' },
    { id: 'flow2api', label: 'Flow2API', short: 'Flow2API', flag: 'sync_flow2api' },
    { id: 'flowmusic2api', label: 'FlowMusic2API', short: 'FlowMusic', flag: 'sync_flowmusic2api' },
    { id: 'vids2api', label: 'Vids2API', short: 'Vids2API', flag: 'sync_vids2api' },
  ];

  const state = {
    initialized: false,
    statusSnapshot: null,
    preflightSnapshot: null,
    accountSyncSnapshot: null,
    colabSnapshot: null,
    skips: { proxy: false, muse: false },
    verifySeq: 0,
    verifyInFlight: false,
    verifyResult: null,
    verifyExpandedInBanner: false,
    retryInFlightKeys: new Set(),
    releaseConfirmOpen: false,
    releaseInFlight: false,
    releaseContext: null,
    releaseReturnFocusEl: null,
    origStopAllColab: null,
  };

  // ==================== 工具函数 ====================

  function esc(val) {
    return String(val == null ? '' : val)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function showToast(msg, ok) {
    if (typeof global.toast === 'function') {
      global.toast(msg, ok);
      return;
    }
    const el = global.document && global.document.getElementById('toast');
    if (el) {
      el.textContent = String(msg || '');
    }
  }

  function pad2(n) {
    return String(n).padStart(2, '0');
  }

  function formatTs(tsSec) {
    const num = Number(tsSec || 0);
    if (!Number.isFinite(num) || num <= 0) return '';
    const d = new Date(num * 1000);
    if (Number.isNaN(d.getTime())) return '';
    return `${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`;
  }

  function formatClock(tsSec) {
    const num = Number(tsSec || 0);
    if (!Number.isFinite(num) || num <= 0) return '';
    const d = new Date(num * 1000);
    if (Number.isNaN(d.getTime())) return '';
    return `${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
  }

  function loadSkips() {
    try {
      const raw = global.localStorage && global.localStorage.getItem(SKIP_STORAGE_KEY);
      if (raw) {
        const parsed = JSON.parse(raw);
        if (parsed && typeof parsed === 'object') {
          state.skips.proxy = !!parsed.proxy;
          state.skips.muse = !!parsed.muse;
        }
      }
    } catch (_) {
      // ignore storage errors
    }
  }

  function saveSkips() {
    try {
      if (global.localStorage) {
        global.localStorage.setItem(SKIP_STORAGE_KEY, JSON.stringify(state.skips));
      }
    } catch (_) {
      // ignore storage errors
    }
  }

  function getDoc() {
    return global.document || null;
  }

  function fetchJson(url, opts) {
    const reqOpts = Object.assign({ cache: 'no-store' }, opts || {});
    return global.fetch(url, reqOpts).then(async (resp) => {
      let data = null;
      try {
        data = await resp.json();
      } catch (_) {
        data = null;
      }
      return { ok: resp.ok, status: resp.status, data };
    });
  }

  // ==================== 一、新手接入：状态计算与渲染 ====================

  function computeOnboardingSteps(statusData, preflightData, skips, verifyResult) {
    const d = statusData || {};
    const svcs = Array.isArray(d.services) ? d.services : [];
    const svcMap = {};
    svcs.forEach((s) => {
      if (s && s.id) svcMap[s.id] = s;
    });

    const checks = (preflightData && Array.isArray(preflightData.checks)) ? preflightData.checks : [];
    const proxyCheck = checks.find((c) => c && c.id === 'proxy') || null;
    const proxyUrl = String(d.proxy_url || '').trim();

    // 步骤 1：配代理（可选，支持跳过）
    let proxyStatus = 'optional';
    let proxyStatusLabel = '可选';
    let proxyDesc = 'Google 系、Muse 与 Colab 需要科学上网；海外或 TUN 模式可跳过直连';
    if (skips && skips.proxy) {
      proxyStatus = 'skipped';
      proxyStatusLabel = '已跳过';
      proxyDesc = '已选择跳过代理配置（直连模式），随时可恢复设置';
    } else if (proxyUrl) {
      if (proxyCheck && (proxyCheck.status === 'warn' || proxyCheck.status === 'error')) {
        proxyStatus = 'optional';
        proxyStatusLabel = '待检查 · 可选';
        proxyDesc = `当前 ${proxyUrl} 未连通，可点击探测或跳过直连`;
      } else {
        proxyStatus = 'done';
        proxyStatusLabel = '已完成';
        proxyDesc = `已配置代理 ${proxyUrl}`;
      }
    }

    // 步骤 2：登 Google（必选）
    const googleOk = GOOGLE_GW_IDS.filter((id) => ((svcMap[id] && svcMap[id].account) || {}).state === 'ok').length;
    const googleStatus = googleOk > 0 ? 'done' : 'todo';
    const googleStatusLabel = googleOk > 0 ? '已完成' : '待完成';
    const googleDesc = googleOk > 0
      ? `已有 ${googleOk}/${GOOGLE_GW_IDS.length} 个 Google 网关凭证就绪`
      : '一处登录 Google，统一同步 AIStudio / Gemini / Flow / Music / Vids';

    // 步骤 3：登 Muse（可选，支持跳过）
    const museOk = ((svcMap.muse2api && svcMap.muse2api.account) || {}).state === 'ok';
    let museStatus = 'optional';
    let museStatusLabel = '可选';
    let museDesc = '独立账号免积分主力，不打算用 Muse 时可直接跳过';
    if (museOk) {
      museStatus = 'done';
      museStatusLabel = '已完成';
      museDesc = 'Muse2API 账号已就绪';
    } else if (skips && skips.muse) {
      museStatus = 'skipped';
      museStatusLabel = '已跳过';
      museDesc = '已跳过 Muse（可选），后续可随时恢复登录';
    }

    // 步骤 4：拿接入地址与只读验证
    const verifyAllPass = !!(
      verifyResult &&
      verifyResult.manager_online && verifyResult.manager_online.status === 'pass' &&
      verifyResult.auth_ok && verifyResult.auth_ok.status === 'pass' &&
      verifyResult.catalog_readable && verifyResult.catalog_readable.status === 'pass'
    );
    const verifyStatus = verifyAllPass ? 'done' : 'todo';
    const verifyStatusLabel = verifyAllPass ? '已验证' : '待验证';
    const verifyDesc = verifyAllPass
      ? '管理端在线、鉴权成功、目录可读均已通过只读验证'
      : '复制 Base URL / API Key，并运行只读验证确认鉴权与目录';

    const steps = [
      {
        key: 'proxy',
        order: '①',
        title: '配代理',
        optional: true,
        skippable: true,
        skipped: !!(skips && skips.proxy),
        status: proxyStatus,
        statusLabel: proxyStatusLabel,
        desc: proxyDesc,
      },
      {
        key: 'google',
        order: '②',
        title: '登 Google',
        optional: false,
        skippable: false,
        skipped: false,
        status: googleStatus,
        statusLabel: googleStatusLabel,
        desc: googleDesc,
      },
      {
        key: 'muse',
        order: '③',
        title: '登 Muse',
        optional: true,
        skippable: true,
        skipped: !!(skips && skips.muse) && !museOk,
        status: museStatus,
        statusLabel: museStatusLabel,
        desc: museDesc,
      },
      {
        key: 'verify',
        order: '④',
        title: '接入与只读验证',
        optional: false,
        skippable: false,
        skipped: false,
        status: verifyStatus,
        statusLabel: verifyStatusLabel,
        desc: verifyDesc,
      },
    ];

    const doneCount = steps.filter((s) => s.status === 'done').length;
    const skippedCount = steps.filter((s) => s.status === 'skipped').length;
    const requiredPending = steps.filter((s) => !s.optional && s.status !== 'done').length;

    return { steps, doneCount, skippedCount, requiredPending };
  }

  function stepBadgeClass(status) {
    if (status === 'done') return 'pg-badge-ok';
    if (status === 'skipped') return 'pg-badge-muted';
    if (status === 'optional') return 'pg-badge-run';
    return 'pg-badge-warn';
  }

  function renderVerifyItemsHtml(res, inFlight) {
    const items = [
      {
        key: 'manager_online',
        name: '1. 管理端在线',
        data: res ? res.manager_online : null,
        idleText: '检查 GET /api/status 管理接口是否可达',
      },
      {
        key: 'auth_ok',
        name: '2. 鉴权成功',
        data: res ? res.auth_ok : null,
        idleText: '读取网关配置并校验 /v1 Bearer 鉴权（不展示密钥）',
      },
      {
        key: 'catalog_readable',
        name: '3. 目录可读',
        data: res ? res.catalog_readable : null,
        idleText: '读取 GET /v1/models 校验模型与路由目录结构',
      },
    ];

    return items.map((it) => {
      let badgeCls = 'pg-badge-muted';
      let badgeText = inFlight ? '检测中…' : '未检测';
      let itemCls = '';
      let detail = it.idleText;
      if (it.data) {
        detail = it.data.detail || it.idleText;
        badgeText = it.data.label || it.data.status;
        if (it.data.status === 'pass') {
          badgeCls = 'pg-badge-ok';
          itemCls = 'is-pass';
        } else if (it.data.status === 'warn') {
          badgeCls = 'pg-badge-warn';
          itemCls = 'is-warn';
        } else {
          badgeCls = 'pg-badge-err';
          itemCls = 'is-fail';
        }
      }
      return `
        <div class="pg-verify-item ${itemCls}" data-verify-item="${it.key}" data-verify-status="${it.data ? esc(it.data.status) : 'idle'}">
          <div class="pg-verify-item-top">
            <span class="pg-verify-item-name">${esc(it.name)}</span>
            <span class="pg-badge ${badgeCls}">${esc(badgeText)}</span>
          </div>
          <div class="pg-verify-item-detail">${esc(detail)}</div>
        </div>
      `;
    }).join('');
  }

  function renderVerifyCardHtml(scope) {
    const res = state.verifyResult;
    const inFlight = state.verifyInFlight;
    const tsHint = res && res.checked_at ? `最近检测：${esc(res.checked_at)}` : '仅执行只读 GET 检查，不发生成请求、不耗额度';
    return `
      <div class="pg-verify-card" data-pg-verify-scope="${esc(scope)}">
        <div class="pg-verify-head">
          <div class="pg-verify-title">
            <span>🔎 接入只读验证</span>
            <span class="pg-badge pg-badge-muted">只读 · 0 额度消耗</span>
          </div>
          <div class="pg-verify-actions">
            <button type="button" class="btn btn-sm btn-primary pg-btn" data-pg-action="run-verify" ${inFlight ? 'disabled' : ''}>
              ${inFlight ? '⏳ 验证中…' : '▶ 运行只读验证'}
            </button>
          </div>
        </div>
        <div class="pg-verify-grid">
          ${renderVerifyItemsHtml(res, inFlight)}
        </div>
        <div class="pg-verify-foot">
          <span>${tsHint} · 如需验证真实生成，请由你主动发起。</span>
          <button type="button" class="pg-step-mini" data-pg-action="open-manual-test">🧪 打开测试台手动生成</button>
        </div>
      </div>
    `;
  }

  function renderOnboardingBanner() {
    const doc = getDoc();
    if (!doc) return;
    const banner = doc.getElementById('onboardingBanner');
    if (!banner) return;

    const computed = computeOnboardingSteps(
      state.statusSnapshot,
      state.preflightSnapshot,
      state.skips,
      state.verifyResult
    );

    const stepCardsHtml = computed.steps.map((st) => {
      let actionsHtml = '';
      if (st.key === 'proxy') {
        actionsHtml = `
          <button type="button" class="pg-step-mini is-primary" data-pg-action="open-settings">⚙ 设置代理</button>
          <button type="button" class="pg-step-mini" data-pg-action="quick-detect-proxy">🔍 探测</button>
          <button type="button" class="pg-step-mini" data-pg-action="toggle-skip" data-pg-step="proxy">${st.skipped ? '恢复' : '跳过'}</button>
        `;
      } else if (st.key === 'google') {
        actionsHtml = `
          <button type="button" class="pg-step-mini is-primary" data-pg-action="open-account-sync">🔑 账号托管</button>
        `;
      } else if (st.key === 'muse') {
        actionsHtml = `
          <button type="button" class="pg-step-mini is-primary" data-pg-action="open-muse">🌐 打开 Muse</button>
          ${st.status === 'done' ? '' : `<button type="button" class="pg-step-mini" data-pg-action="toggle-skip" data-pg-step="muse">${st.skipped ? '恢复' : '跳过'}</button>`}
        `;
      } else if (st.key === 'verify') {
        actionsHtml = `
          <button type="button" class="pg-step-mini is-primary" data-pg-action="run-verify" ${state.verifyInFlight ? 'disabled' : ''}>${state.verifyInFlight ? '验证中…' : '🔎 只读验证'}</button>
          <button type="button" class="pg-step-mini" data-pg-action="open-v1">🔌 聚合网关</button>
        `;
      }

      return `
        <div class="pg-step-card is-${st.status}" data-pg-step-card="${st.key}" data-pg-step-status="${st.status}">
          <div class="pg-step-top">
            <span class="pg-step-name">${st.order} ${esc(st.title)}</span>
            <span class="pg-badge ${stepBadgeClass(st.status)}">${esc(st.statusLabel)}</span>
          </div>
          <div class="pg-step-desc">${esc(st.desc)}</div>
          <div class="pg-step-actions">${actionsHtml}</div>
        </div>
      `;
    }).join('');

    let wrap = banner.querySelector('[data-pg-onboarding-root="1"]');
    if (!wrap) {
      banner.innerHTML = '';
      wrap = doc.createElement('div');
      wrap.className = 'pg-onboard-wrap';
      wrap.setAttribute('data-pg-onboarding-root', '1');
      banner.appendChild(wrap);
    }

    const showVerifyInBanner = state.verifyExpandedInBanner || !!state.verifyResult || state.verifyInFlight;
    wrap.innerHTML = `
      <div class="pg-onboard-head">
        <div class="pg-onboard-title">
          <strong>👋 新手接入引导：</strong>把 Google 系与可选 Muse / Colab 聚合成统一本机 <code>/v1</code> 接口（代理与 Muse 可按需跳过）。
        </div>
        <div class="pg-onboard-progress">
          <span class="pg-badge pg-badge-ok">已完成 ${computed.doneCount}/4</span>
          ${computed.skippedCount > 0 ? `<span class="pg-badge pg-badge-muted">已跳过 ${computed.skippedCount} 项</span>` : ''}
          ${computed.requiredPending > 0 ? `<span class="pg-badge pg-badge-warn">待完成必选 ${computed.requiredPending} 项</span>` : '<span class="pg-badge pg-badge-ok">核心接入已就绪</span>'}
          <button type="button" class="btn btn-sm pg-btn" data-pg-action="open-preflight">🧪 环境自检</button>
          <button type="button" class="btn btn-sm pg-btn" data-pg-action="dismiss-onboarding" title="暂时隐藏此引导条">✕ 隐藏</button>
        </div>
      </div>
      <div class="pg-onboard-steps">${stepCardsHtml}</div>
      ${showVerifyInBanner ? renderVerifyCardHtml('banner') : ''}
    `;
  }

  function renderV1ConnectVerifyBox() {
    const doc = getDoc();
    if (!doc) return;
    const panel = doc.getElementById('v1PanelConnect');
    if (!panel) return;
    let host = doc.getElementById('pgV1ReadonlyVerifyHost');
    if (!host) {
      host = doc.createElement('div');
      host.id = 'pgV1ReadonlyVerifyHost';
      const examples = doc.getElementById('v1Examples');
      if (examples && examples.parentNode === panel) {
        panel.insertBefore(host, examples);
      } else {
        panel.appendChild(host);
      }
    }
    host.innerHTML = renderVerifyCardHtml('v1-connect');
  }

  async function runReadonlyVerify(source) {
    if (state.verifyInFlight) return state.verifyResult;
    const seq = ++state.verifySeq;
    state.verifyInFlight = true;
    if (source === 'banner') {
      state.verifyExpandedInBanner = true;
    }
    renderOnboardingBanner();
    renderV1ConnectVerifyBox();

    const result = {
      checked_at: formatClock(Math.floor(Date.now() / 1000)),
      manager_online: { status: 'fail', label: '离线', detail: '未检测' },
      auth_ok: { status: 'fail', label: '未检测', detail: '等待检查' },
      catalog_readable: { status: 'fail', label: '未检测', detail: '等待检查' },
    };

    // 1) 管理端在线：只读 GET /api/status
    try {
      const stResp = await fetchJson('/api/status', { method: 'GET' });
      if (seq !== state.verifySeq) return null;
      if (stResp.ok && stResp.data && typeof stResp.data === 'object') {
        const runCnt = Number(stResp.data.running_count || 0);
        const totCnt = Number(stResp.data.total_count || 0);
        result.manager_online = {
          status: 'pass',
          label: '在线',
          detail: `管理端在线 · 当前运行 ${runCnt}/${totCnt} 个底层网关`,
        };
        state.statusSnapshot = stResp.data;
      } else {
        result.manager_online = {
          status: 'fail',
          label: '异常',
          detail: `GET /api/status 返回 HTTP ${stResp.status}`,
        };
      }
    } catch (err) {
      if (seq !== state.verifySeq) return null;
      result.manager_online = {
        status: 'fail',
        label: '离线',
        detail: `无法连接管理端：${err && err.message ? err.message : '网络错误'}`,
      };
    }

    // 2) 鉴权成功 + 3) 目录可读：只读 GET /api/v1-gateway -> GET /v1/models（绝不发生成请求、绝不外泄 Key）
    let gwCfg = null;
    try {
      const gwResp = await fetchJson('/api/v1-gateway', { method: 'GET' });
      if (seq !== state.verifySeq) return null;
      if (gwResp.ok && gwResp.data && gwResp.data.gateway) {
        gwCfg = gwResp.data.gateway;
      } else {
        result.auth_ok = {
          status: 'fail',
          label: '配置失败',
          detail: `读取聚合网关配置失败 (HTTP ${gwResp.status})`,
        };
        result.catalog_readable = {
          status: 'fail',
          label: '未就绪',
          detail: '未获取到聚合网关配置，无法验证模型目录',
        };
      }
    } catch (err) {
      if (seq !== state.verifySeq) return null;
      result.auth_ok = {
        status: 'fail',
        label: '配置失败',
        detail: `读取聚合网关配置异常：${err && err.message ? err.message : '网络错误'}`,
      };
      result.catalog_readable = {
        status: 'fail',
        label: '未就绪',
        detail: '无法连接聚合网关配置接口',
      };
    }

    if (gwCfg) {
      const authRequired = gwCfg.auth_required !== false;
      const localApiKey = String(gwCfg.api_key || '').trim();
      if (authRequired && !localApiKey) {
        result.auth_ok = {
          status: 'fail',
          label: '缺少密钥',
          detail: '聚合网关已开启鉴权，但当前未生成有效 API Key',
        };
        result.catalog_readable = {
          status: 'fail',
          label: '受阻',
          detail: '缺少有效鉴权凭据，无法读取 /v1/models',
        };
      } else {
        const headers = {};
        if (localApiKey) {
          headers.Authorization = `Bearer ${localApiKey}`;
        }
        try {
          const modResp = await fetchJson('/v1/models', { method: 'GET', headers });
          if (seq !== state.verifySeq) return null;
          if (modResp.status === 401 || modResp.status === 403) {
            result.auth_ok = {
              status: 'fail',
              label: '鉴权失败',
              detail: `GET /v1/models 返回 HTTP ${modResp.status}，请检查或重新生成 API Key`,
            };
            result.catalog_readable = {
              status: 'fail',
              label: '受阻',
              detail: '鉴权未通过，模型目录不可读',
            };
          } else if (!modResp.ok) {
            result.auth_ok = {
              status: 'fail',
              label: '请求失败',
              detail: `GET /v1/models 返回 HTTP ${modResp.status}`,
            };
            result.catalog_readable = {
              status: 'fail',
              label: '不可读',
              detail: `目录接口返回异常状态 (HTTP ${modResp.status})`,
            };
          } else {
            result.auth_ok = {
              status: 'pass',
              label: '鉴权成功',
              detail: authRequired ? 'Bearer Key 鉴权校验通过' : '本机免鉴权模式校验通过',
            };
            const list = modResp.data && Array.isArray(modResp.data.data) ? modResp.data.data : null;
            if (!list) {
              result.catalog_readable = {
                status: 'fail',
                label: '格式异常',
                detail: '/v1/models 返回结果缺少 data 数组',
              };
            } else if (list.length === 0) {
              result.catalog_readable = {
                status: 'warn',
                label: '目录为空',
                detail: '接口可读，但当前暂无可用模型（请先启动至少一个已登录网关）',
              };
            } else {
              let routeCount = 0;
              let modelCount = 0;
              list.forEach((m) => {
                const id = String((m && m.id) || '');
                if (id.startsWith('auto/')) routeCount += 1;
                else modelCount += 1;
              });
              result.catalog_readable = {
                status: 'pass',
                label: '目录可读',
                detail: `共 ${list.length} 条（${modelCount} 个模型 + ${routeCount} 个自动路由）`,
              };
            }
          }
        } catch (err) {
          if (seq !== state.verifySeq) return null;
          result.auth_ok = {
            status: 'fail',
            label: '校验异常',
            detail: `请求 /v1/models 失败：${err && err.message ? err.message : '网络错误'}`,
          };
          result.catalog_readable = {
            status: 'fail',
            label: '不可读',
            detail: '目录接口请求异常',
          };
        }
      }
    }

    if (seq !== state.verifySeq) return null;
    state.verifyInFlight = false;
    state.verifyResult = result;
    renderOnboardingBanner();
    renderV1ConnectVerifyBox();

    const allPass =
      result.manager_online.status === 'pass' &&
      result.auth_ok.status === 'pass' &&
      result.catalog_readable.status === 'pass';
    showToast(
      allPass ? '只读验证全部通过：管理端在线、鉴权成功、目录可读' : '只读验证已完成，请查看分项结果',
      allPass
    );
    return result;
  }

  function toggleOnboardingSkip(stepKey) {
    if (stepKey !== 'proxy' && stepKey !== 'muse') return;
    state.skips[stepKey] = !state.skips[stepKey];
    saveSkips();
    renderOnboardingBanner();
    const label = stepKey === 'proxy' ? '代理配置' : 'Muse 登录';
    showToast(state.skips[stepKey] ? `已跳过「${label}」（可选步骤）` : `已恢复「${label}」步骤`, true);
  }

  function openManualTestTrigger() {
    const svcs = (state.statusSnapshot && Array.isArray(state.statusSnapshot.services))
      ? state.statusSnapshot.services
      : [];
    const running = svcs.find((s) => s && s.running);
    if (!running) {
      showToast('当前暂无运行中的底层网关，请先启动至少一个网关后再手动点击「测试」', false);
      return;
    }
    if (typeof global.closeV1Gateway === 'function') {
      try { global.closeV1Gateway(); } catch (_) {}
    }
    if (typeof global.openTestModal === 'function') {
      global.openTestModal(running.id, running.name || running.id);
    } else {
      showToast(`请点击主表「${running.name || running.id}」行的「测试」按钮手动发起生成测试`, true);
    }
  }

  async function quickDetectProxyFromBanner() {
    try {
      const resp = await fetchJson('/api/proxy/detect', { method: 'GET' });
      const list = (resp.data && Array.isArray(resp.data.detected)) ? resp.data.detected : [];
      if (list.length > 0) {
        showToast(`探测到本机代理 ${list[0].url}（${list[0].label || '本地代理'}），请在「⚙ 设置」中确认保存`, true);
      } else {
        showToast('未探测到常见本机代理端口，如直连或 TUN 模式可直接点「跳过」', true);
      }
    } catch (err) {
      showToast('代理探测失败：' + (err && err.message ? err.message : String(err)), false);
    }
  }

  // ==================== 二、账号托管：按网关同步结果、上次成功、下次可重试与局部重试 ====================

  function getGatewaySyncMeta(g, nowSec) {
    const enabled = g.enabled !== false;
    const syncStatus = String(g.sync_status || 'idle');
    const syncOutcome = String(g.sync_outcome || 'idle');
    const healPaused = !!g.heal_paused;
    const nextRetryAt = Number(g.next_retry_at || 0);
    const retryLeftSec = g.retry_left_sec != null
      ? Math.max(0, Number(g.retry_left_sec))
      : (nextRetryAt > nowSec ? Math.max(0, nextRetryAt - nowSec) : 0);

    let resultBadgeCls = 'pg-badge-muted';
    let resultBadgeText = '未同步';
    if (!enabled) {
      resultBadgeCls = 'pg-badge-muted';
      resultBadgeText = '未启用';
    } else if (syncStatus === 'ok') {
      resultBadgeCls = 'pg-badge-ok';
      resultBadgeText = syncOutcome === 'skipped_healthy' ? '健康跳过' : '同步成功';
    } else if (syncStatus === 'err') {
      resultBadgeCls = 'pg-badge-err';
      resultBadgeText = '同步失败';
    }

    const lastSuccessText = g.last_success_at ? formatTs(g.last_success_at) : '从未成功';

    let nextRetryText = '—';
    if (!enabled) {
      nextRetryText = '未启用';
    } else if (healPaused) {
      nextRetryText = '已熔断 · 需重登';
    } else if (nextRetryAt > nowSec && retryLeftSec > 0) {
      const mins = Math.max(1, Math.ceil(retryLeftSec / 60));
      nextRetryText = `${formatClock(nextRetryAt)}（剩 ${mins}m）`;
    } else if (syncStatus === 'err') {
      nextRetryText = '可立即重试';
    }

    const defaultMsg = !enabled
      ? '已关闭该网关同步'
      : (syncStatus === 'idle' ? '尚无同步记录' : (syncStatus === 'ok' ? '同步完成' : '同步失败，可局部重试'));

    return {
      enabled,
      syncStatus,
      healPaused,
      resultBadgeCls,
      resultBadgeText,
      message: String(g.sync_message || defaultMsg),
      lastSuccessText,
      nextRetryText,
      canRetrySingle: enabled && (syncStatus === 'err' || healPaused),
    };
  }

  function getAccountFailedTargets(acc) {
    if (Array.isArray(acc.failed_targets)) {
      return acc.failed_targets.filter(Boolean);
    }
    const gws = acc.gateways || {};
    return GW_META
      .filter((m) => acc[m.flag] !== false && gws[m.id] && gws[m.id].sync_status === 'err')
      .map((m) => m.id);
  }

  function renderAccountSync(st) {
    state.accountSyncSnapshot = st || null;
    const doc = getDoc();
    if (!doc || !st) return;
    const box = doc.getElementById('accountSyncList');
    if (!box) return;

    const allBtn = doc.getElementById('btnSyncAllAccounts');
    if (allBtn) {
      allBtn.disabled = !!st.healing;
      allBtn.textContent = st.healing ? '⏳ 批量同步中...' : '🔄 全部同步';
    }
    if (!st.chrome_available) {
      box.innerHTML = '<div class="pg-acc-foot" style="color:var(--pg-err-text);">未检测到本机 Chrome 或 Edge 浏览器，无法启动独立登录窗口。</div>';
      return;
    }

    const list = Array.isArray(st.accounts) ? st.accounts : [];
    if (!list.length) {
      box.innerHTML = '<div class="pg-acc-foot" style="padding:12px;text-align:center;">暂无已纳管账号，请在上方输入 Google 邮箱添加。</div>';
      return;
    }

    const nowSec = Math.floor(Date.now() / 1000);
    box.innerHTML = list.map((a) => {
      const em = esc(a.email);
      const failedTargets = getAccountFailedTargets(a);
      const failedCount = failedTargets.length;
      const failedCsv = failedTargets.join(',');
      const retryAllKey = `${a.email}|${failedCsv}`;
      const isRetryingFailed = state.retryInFlightKeys.has(retryAllKey);

      const liveMeta = {
        ok: { text: '● 实时正常', cls: 'pg-badge-ok' },
        warn: { text: '● 含续期告警', cls: 'pg-badge-warn' },
        err: { text: '● 含离线/过期', cls: 'pg-badge-err' },
        offline: { text: '● 网关未运行', cls: 'pg-badge-muted' },
      };
      const lm = liveMeta[a.live_status] || liveMeta.offline;
      const tierTag = a.tier
        ? `<span class="pg-badge pg-badge-run">${esc(a.tier)}</span>`
        : '<span class="pg-badge pg-badge-muted">未知订阅</span>';
      const profTag = a.profile_ready
        ? '<span class="pg-badge pg-badge-ok">独立环境就绪</span>'
        : '<span class="pg-badge pg-badge-warn">需先登录一次</span>';
      const openTag = a.browser_open ? '<span class="pg-badge pg-badge-run">登录窗口已开</span>' : '';
      const cdTag = a.cooldown_left_min > 0
        ? `<span class="pg-badge pg-badge-muted">冷却 ${esc(a.cooldown_left_min)}m</span>`
        : '';
      const pausedList = Array.isArray(a.heal_paused_targets) ? a.heal_paused_targets : [];
      const pausedTag = pausedList.length > 0
        ? `<span class="pg-badge pg-badge-err" title="连续自动续登失败已熔断暂停，请人工重登">熔断: ${esc(pausedList.join(', '))}</span>`
        : '';

      const gws = a.gateways || {};
      const rowsHtml = GW_META.map((m) => {
        const g = Object.assign({ enabled: a[m.flag] !== false, state: 'offline', label: '未知' }, gws[m.id] || {});
        const meta = getGatewaySyncMeta(g, nowSec);
        const singleKey = `${a.email}|${m.id}`;
        const singleBusy = state.retryInFlightKeys.has(singleKey) || isRetryingFailed;
        const rowCls = [
          'pg-gw-row',
          meta.enabled ? '' : 'is-disabled',
          meta.syncStatus === 'err' ? 'is-err' : '',
        ].filter(Boolean).join(' ');

        return `
          <div class="${rowCls}" data-pg-gw-row="${m.id}" data-pg-sync-status="${esc(meta.syncStatus)}">
            <div class="pg-gw-name">
              <span>${esc(m.label)}</span>
              <span class="pg-gw-live">实时：${esc(g.label || g.state || '未知')}</span>
            </div>
            <div><span class="pg-badge ${meta.resultBadgeCls}">${esc(meta.resultBadgeText)}</span></div>
            <div class="pg-gw-msg" title="${esc(meta.message)}">${esc(meta.message)}</div>
            <div class="pg-gw-time">
              <span>上次成功</span>
              <b>${esc(meta.lastSuccessText)}</b>
            </div>
            <div class="pg-gw-time">
              <span>下次可重试</span>
              <b>${esc(meta.nextRetryText)}</b>
            </div>
            <div class="pg-gw-retry-cell">
              ${meta.canRetrySingle
                ? `<button type="button" class="pg-step-mini is-primary pg-gw-retry-btn" data-pg-action="retry-one" data-pg-email="${em}" data-pg-target="${m.id}" ${singleBusy ? 'disabled' : ''}>${singleBusy ? '重试中…' : '重试'}</button>`
                : ''
              }
            </div>
          </div>
        `;
      }).join('');

      const syncTime = a.last_sync_at ? formatTs(a.last_sync_at) : '从未同步';
      const lastSuccessSummary = a.last_success_at ? formatTs(a.last_success_at) : '从未成功';

      return `
        <div class="pg-acc-card account-sync-card" data-pg-account-card="${em}" data-account-email="${em}">
          <div class="pg-acc-head">
            <div class="pg-acc-meta">
              <strong class="pg-acc-email">${em}</strong>
              ${tierTag}
              <span class="pg-badge ${lm.cls}">${lm.text}</span>
              ${profTag}${openTag}${cdTag}${pausedTag}
            </div>
            <div class="pg-acc-actions">
              <button type="button" class="btn btn-sm pg-btn btn-account-login" data-pg-action="login" data-pg-email="${em}">🌐 登录</button>
              ${failedCount > 0
                ? `<button type="button" class="btn btn-sm btn-primary pg-btn" data-pg-action="retry-failed" data-pg-email="${em}" data-pg-targets="${esc(failedCsv)}" title="仅重试失败网关：${esc(failedTargets.join(', '))}" ${isRetryingFailed ? 'disabled' : ''}>${isRetryingFailed ? '⏳ 重试失败项…' : `🔁 仅重试失败项 (${failedCount})`}</button>`
                : ''
              }
              <button type="button" class="btn btn-sm ${failedCount > 0 ? '' : 'btn-primary'} pg-btn" data-pg-action="sync-account" data-pg-email="${em}">🔄 同步</button>
              <button type="button" class="btn btn-sm btn-danger pg-btn" data-pg-action="delete-account" data-pg-email="${em}">删除</button>
            </div>
          </div>

          <div class="pg-gw-matrix">${rowsHtml}</div>

          <div class="pg-acc-flags">
            ${GW_META.map((m) => `
              <label>
                <input type="checkbox" data-pg-flag="${m.flag}" data-pg-email="${em}" ${a[m.flag] !== false ? 'checked' : ''}>
                ${esc(m.label)}
              </label>
            `).join('')}
            <label>
              <input type="checkbox" data-pg-flag="auto_heal" data-pg-email="${em}" ${a.auto_heal ? 'checked' : ''}>
              失效后台自动续登
            </label>
            ${a.proxy_url ? `<span style="color:var(--pg-muted);">代理: ${esc(a.proxy_url)}</span>` : ''}
          </div>

          <div class="pg-acc-foot">
            最近同步 [${esc(syncTime)}] · 最近成功 [${esc(lastSuccessSummary)}] · ${esc(a.last_message || '就绪')}
          </div>
        </div>
      `;
    }).join('');
    global.focusPendingAccount?.(box, list);
  }

  async function retryFailedAccountSync(email, targets, btnEl) {
    const cleanEmail = String(email || '').trim();
    const list = Array.isArray(targets)
      ? targets.map((t) => String(t || '').trim()).filter(Boolean)
      : String(targets || '').split(',').map((t) => t.trim()).filter(Boolean);
    if (!cleanEmail) return null;
    if (!list.length) {
      showToast('当前账号没有待重试的失败网关', true);
      return null;
    }

    const key = `${cleanEmail}|${list.join(',')}`;
    if (state.retryInFlightKeys.has(key)) return null;
    state.retryInFlightKeys.add(key);
    if (btnEl) btnEl.disabled = true;
    if (state.accountSyncSnapshot) renderAccountSync(state.accountSyncSnapshot);

    try {
      const resp = await fetchJson('/api/account-sync/sync', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          email: cleanEmail,
          only_failed: true,
          targets: list,
        }),
      });
      const d = resp.data || {};
      showToast(d.message || (d.ok ? '局部重试完成' : '局部重试失败'), !!d.ok);
      if (d.state) renderAccountSync(d.state);
      if (d.status && typeof global.applyState === 'function') {
        global.applyState(d.status);
      }
      return d;
    } catch (err) {
      showToast('局部重试请求异常：' + (err && err.message ? err.message : String(err)), false);
      return null;
    } finally {
      state.retryInFlightKeys.delete(key);
      if (btnEl) btnEl.disabled = false;
      if (state.accountSyncSnapshot) renderAccountSync(state.accountSyncSnapshot);
    }
  }

  // ==================== 三、Colab 算力：三态区分（授权正常 / 空闲 / 运行中）与释放前确认 ====================

  function parseUsageRate(usageText) {
    const m = String(usageText || '').match(/Usage rate:\s*([^\r\n]+)/i);
    return m ? m[1].trim() : '0.00/hr';
  }

  function classifyColabState(colab, emailOverride, opts) {
    const c = colab || {};
    const aggregate = !!(opts && opts.aggregate);
    if (!c.installed) {
      return {
        email: String(emailOverride || c.active_email || ''),
        authCode: 'uninstalled',
        authLabel: '未安装 CLI',
        authTone: 'muted',
        runCode: 'unready',
        runLabel: '未就绪',
        runTone: 'muted',
        activeSessions: 0,
        computeUnits: '--',
        usageRate: '0.00/hr',
        summaryText: '未安装 google-colab-cli',
      };
    }

    const accs = Array.isArray(c.accounts) ? c.accounts : [];
    const targetEmail = String(emailOverride || c.active_email || (accs[0] && accs[0].email) || '');
    const curAcc = (!aggregate && accs.length)
      ? (accs.find((a) => a && a.email === targetEmail) || null)
      : null;
    const isLoggingIn = !!c.logging_in && (aggregate || !targetEmail || !c.login_email || c.login_email === targetEmail);
    const authenticated = curAcc ? !!curAcc.authenticated : !!c.authenticated;
    const activeSessions = curAcc
      ? Number(curAcc.active_sessions || 0)
      : Number(c.active_sessions || 0);
    const computeUnits = (curAcc && curAcc.compute_units) || c.total_cu_text || (authenticated ? '0.00 CU' : '未授权');
    const usageRate = parseUsageRate((curAcc && curAcc.usage_text) || c.usage_text || '');

    if (isLoggingIn) {
      return {
        email: targetEmail,
        authCode: 'authorizing',
        authLabel: '等待授权码',
        authTone: 'warn',
        runCode: 'unready',
        runLabel: '未就绪',
        runTone: 'muted',
        activeSessions: 0,
        computeUnits,
        usageRate,
        summaryText: '等待完成 Google OAuth 授权',
      };
    }

    if (!authenticated) {
      return {
        email: targetEmail,
        authCode: 'unauthenticated',
        authLabel: '未授权',
        authTone: 'warn',
        runCode: 'unready',
        runLabel: '未就绪',
        runTone: 'muted',
        activeSessions: 0,
        computeUnits: '未授权',
        usageRate: '0.00/hr',
        summaryText: '未授权 · 请先授权账号',
      };
    }

    if (activeSessions > 0) {
      return {
        email: targetEmail,
        authCode: 'authorized',
        authLabel: '授权正常',
        authTone: 'ok',
        runCode: 'running',
        runLabel: `运行中（${activeSessions} 个会话）`,
        runTone: 'run',
        activeSessions,
        computeUnits,
        usageRate,
        summaryText: `授权正常 · 运行中（${activeSessions} 个会话，计费中）`,
      };
    }

    return {
      email: targetEmail,
      authCode: 'authorized',
      authLabel: '授权正常',
      authTone: 'ok',
      runCode: 'idle',
      runLabel: '空闲（0 会话）',
      runTone: 'muted',
      activeSessions: 0,
      computeUnits,
      usageRate,
      summaryText: '授权正常 · 空闲（0 消耗）',
    };
  }

  function renderColabTriState(colab, emailOverride) {
    if (colab) state.colabSnapshot = colab;
    const doc = getDoc();
    if (!doc) return;
    const modal = doc.getElementById('colabModal');
    const metrics = doc.getElementById('colabCompactMetrics');
    if (!modal || !metrics) return;

    const sel = doc.getElementById('colabAccountSelect');
    const selectedEmail = emailOverride || (sel && sel.value) || (state.colabSnapshot && state.colabSnapshot.active_email) || '';
    const tri = classifyColabState(state.colabSnapshot, selectedEmail);

    let bar = doc.getElementById('pgColabTriBar');
    if (!bar) {
      bar = doc.createElement('div');
      bar.id = 'pgColabTriBar';
      bar.className = 'pg-colab-tri-bar';
      metrics.parentNode.insertBefore(bar, metrics);
    }

    bar.setAttribute('data-auth-state', tri.authCode);
    bar.setAttribute('data-run-state', tri.runCode);
    bar.innerHTML = `
      <div class="pg-colab-tri-badges">
        <span class="pg-badge pg-badge-${tri.authTone}" data-pg-colab-auth="${esc(tri.authCode)}">${esc(tri.authLabel)}</span>
        <span class="pg-badge pg-badge-${tri.runTone}" data-pg-colab-run="${esc(tri.runCode)}">${esc(tri.runLabel)}</span>
      </div>
      <span class="pg-colab-tri-hint">${esc(tri.summaryText)}</span>
    `;
  }

  function updateMainTableColabTriBadge(statusData) {
    const doc = getDoc();
    if (!doc || !statusData || !statusData.colab) return;
    const tbody = doc.getElementById('tbody');
    if (!tbody || typeof tbody.querySelectorAll !== 'function') return;

    const rows = tbody.querySelectorAll('tr');
    let colabRow = null;
    for (let i = 0; i < rows.length; i += 1) {
      const html = rows[i].innerHTML || '';
      if (html.indexOf('openColabModal') !== -1) {
        colabRow = rows[i];
        break;
      }
    }
    if (!colabRow) return;

    const cells = colabRow.querySelectorAll ? colabRow.querySelectorAll('td') : [];
    if (!cells || cells.length < 3) return;
    const tri = classifyColabState(statusData.colab, '', { aggregate: true });
    const sig = `${tri.authCode}|${tri.runCode}|${tri.activeSessions}`;
    if (cells[1].getAttribute && cells[1].getAttribute('data-pg-tri-sig') === sig) {
      return;
    }
    if (cells[1].setAttribute) cells[1].setAttribute('data-pg-tri-sig', sig);
    cells[1].innerHTML = `
      <span class="pg-colab-inline-tri" data-pg-colab-auth="${esc(tri.authCode)}" data-pg-colab-run="${esc(tri.runCode)}">
        <span class="pg-badge pg-badge-${tri.authTone}">${esc(tri.authLabel)}</span>
        <span class="pg-badge pg-badge-${tri.runTone}">${esc(tri.runLabel)}</span>
      </span>
    `;
  }

  function ensureReleaseConfirmOverlay() {
    const doc = getDoc();
    if (!doc || !doc.body) return null;
    let overlay = doc.getElementById('pgColabReleaseOverlay');
    if (overlay) return overlay;

    overlay = doc.createElement('div');
    overlay.id = 'pgColabReleaseOverlay';
    overlay.className = 'pg-confirm-overlay';
    overlay.setAttribute('role', 'alertdialog');
    overlay.setAttribute('aria-modal', 'true');
    overlay.setAttribute('aria-labelledby', 'pgColabReleaseTitle');
    overlay.innerHTML = `
      <div class="pg-confirm-dialog">
        <div class="pg-confirm-head">
          <span id="pgColabReleaseTitle">确认释放 Colab 会话</span>
          <button type="button" class="btn btn-sm pg-btn" id="pgBtnCloseColabRelease" data-pg-action="cancel-colab-release" aria-label="关闭确认框">✕</button>
        </div>
        <div class="pg-confirm-body">
          <div class="pg-confirm-summary" id="pgColabReleaseSummary"></div>
          <ul class="pg-confirm-impact" id="pgColabReleaseImpact">
            <li>立即终止该账号下全部活跃 Colab GPU/TPU/CPU 会话（<code>colab stop --all</code>）。</li>
            <li>正在运行中的脚本、推理或音视频任务将被强制中断。</li>
            <li>未保存到 Google Drive 的临时文件和显存状态将会丢失。</li>
            <li>释放后立即停止计算单元（CU）持续消耗。</li>
          </ul>
        </div>
        <div class="pg-confirm-foot">
          <button type="button" class="btn pg-btn" id="pgBtnCancelColabRelease" data-pg-action="cancel-colab-release">取消</button>
          <button type="button" class="btn btn-danger pg-btn" id="pgBtnConfirmColabRelease" data-pg-action="confirm-colab-release">确认释放</button>
        </div>
      </div>
    `;
    doc.body.appendChild(overlay);

    overlay.addEventListener('click', (ev) => {
      if (ev.target === overlay && !state.releaseInFlight) {
        closeColabReleaseConfirm();
        return;
      }
      const btn = ev.target && ev.target.closest ? ev.target.closest('[data-pg-action]') : null;
      if (!btn) return;
      const act = btn.getAttribute('data-pg-action');
      if (act === 'cancel-colab-release' && !state.releaseInFlight) {
        closeColabReleaseConfirm();
      } else if (act === 'confirm-colab-release') {
        confirmColabRelease();
      }
    });

    overlay.addEventListener('keydown', (ev) => {
      if (!state.releaseConfirmOpen) return;
      if (ev.key === 'Escape') {
        ev.preventDefault();
        ev.stopPropagation();
        if (typeof ev.stopImmediatePropagation === 'function') ev.stopImmediatePropagation();
        if (!state.releaseInFlight) closeColabReleaseConfirm();
        return;
      }
      if (ev.key === 'Tab') {
        const focusables = overlay.querySelectorAll('button:not([disabled])');
        if (focusables.length >= 2) {
          const first = focusables[0];
          const last = focusables[focusables.length - 1];
          if (ev.shiftKey && doc.activeElement === first) {
            ev.preventDefault();
            last.focus();
          } else if (!ev.shiftKey && doc.activeElement === last) {
            ev.preventDefault();
            first.focus();
          }
        }
      }
    });

    return overlay;
  }

  function requestStopAllColabSessions(emailOverride, triggerEl) {
    const doc = getDoc();
    if (!doc) return;
    if (state.releaseConfirmOpen) return;

    const sel = doc.getElementById('colabAccountSelect');
    const colabData = state.colabSnapshot || (state.statusSnapshot && state.statusSnapshot.colab) || null;
    const email = String(
      emailOverride ||
      (sel && sel.value) ||
      (colabData && colabData.active_email) ||
      ''
    );

    const tri = classifyColabState(colabData, email);
    const knownSessions = colabData !== null && colabData !== undefined;
    const sessionCount = tri.activeSessions;

    state.releaseContext = {
      email,
      knownSessions,
      sessionCount,
      tri,
    };
    state.releaseReturnFocusEl = triggerEl || doc.activeElement || null;

    const overlay = ensureReleaseConfirmOverlay();
    if (!overlay) return;

    const summaryEl = doc.getElementById('pgColabReleaseSummary');
    if (summaryEl) {
      const sessText = knownSessions
        ? (sessionCount > 0 ? `${sessionCount} 个活跃会话` : '0 个活跃会话（空闲）')
        : '未知（建议先刷新额度）';
      summaryEl.innerHTML = `
        <div class="pg-confirm-kv">
          <span>目标账号</span>
          <strong>${esc(email || '当前默认账号')}</strong>
        </div>
        <div class="pg-confirm-kv">
          <span>当前状态</span>
          <strong>${esc(tri.authLabel)} · ${esc(tri.runLabel)}</strong>
        </div>
        <div class="pg-confirm-kv">
          <span>活跃会话数</span>
          <strong data-pg-release-sessions="${knownSessions ? sessionCount : 'unknown'}">${esc(sessText)}</strong>
        </div>
        <div class="pg-confirm-kv">
          <span>余额 / 消耗速率</span>
          <strong>${esc(tri.computeUnits)} · ${esc(tri.usageRate)}</strong>
        </div>
      `;
    }

    const confirmBtn = doc.getElementById('pgBtnConfirmColabRelease');
    if (confirmBtn) {
      confirmBtn.disabled = false;
      confirmBtn.textContent = sessionCount > 0
        ? `确认释放 ${sessionCount} 个会话`
        : '确认执行释放';
    }

    state.releaseConfirmOpen = true;
    overlay.classList.add('show');

    const cancelBtn = doc.getElementById('pgBtnCancelColabRelease');
    if (cancelBtn && typeof cancelBtn.focus === 'function') {
      cancelBtn.focus();
    }
  }

  function closeColabReleaseConfirm() {
    const doc = getDoc();
    const overlay = doc && doc.getElementById('pgColabReleaseOverlay');
    if (overlay) overlay.classList.remove('show');
    state.releaseConfirmOpen = false;
    state.releaseContext = null;
    const ret = state.releaseReturnFocusEl;
    state.releaseReturnFocusEl = null;
    if (ret && typeof ret.focus === 'function') {
      try { ret.focus(); } catch (_) {}
    }
  }

  async function confirmColabRelease() {
    if (state.releaseInFlight || !state.releaseContext) return;
    const doc = getDoc();
    const confirmBtn = doc && doc.getElementById('pgBtnConfirmColabRelease');
    const cancelBtn = doc && doc.getElementById('pgBtnCancelColabRelease');
    const email = state.releaseContext.email || '';

    state.releaseInFlight = true;
    if (confirmBtn) {
      confirmBtn.disabled = true;
      confirmBtn.textContent = '⏳ 释放中…';
    }
    if (cancelBtn) cancelBtn.disabled = true;

    try {
      const resp = await fetchJson('/api/colab/stop-all', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email }),
      });
      const d = resp.data || {};
      showToast(d.message || (d.ok ? '已发送释放指令' : '释放失败'), !!d.ok);
      if (d.colab) {
        state.colabSnapshot = d.colab;
        if (typeof global.renderColabModal === 'function') {
          global.renderColabModal(d.colab);
        } else {
          renderColabTriState(d.colab, email);
        }
      }
      if (typeof global.pollStatus === 'function') {
        global.pollStatus();
      }
      closeColabReleaseConfirm();
      return d;
    } catch (err) {
      showToast('释放会话异常：' + (err && err.message ? err.message : String(err)), false);
      return null;
    } finally {
      state.releaseInFlight = false;
      if (confirmBtn) confirmBtn.disabled = false;
      if (cancelBtn) cancelBtn.disabled = false;
    }
  }

  // ==================== 四、容器级事件委托与兼容桥接 ====================

  function bindDelegatedEvents() {
    const doc = getDoc();
    if (!doc) return;

    // 1) 新手引导条事件委托
    const banner = doc.getElementById('onboardingBanner');
    if (banner && !banner.__pgBound) {
      banner.__pgBound = true;
      banner.addEventListener('click', (ev) => {
        const target = ev.target && ev.target.closest ? ev.target.closest('[data-pg-action]') : null;
        if (!target) return;
        const act = target.getAttribute('data-pg-action');
        if (act === 'open-settings' && typeof global.openAlertSettingsModal === 'function') {
          global.openAlertSettingsModal();
        } else if (act === 'quick-detect-proxy') {
          quickDetectProxyFromBanner();
        } else if (act === 'toggle-skip') {
          toggleOnboardingSkip(target.getAttribute('data-pg-step'));
        } else if (act === 'open-account-sync' && typeof global.openAccountSyncModal === 'function') {
          global.openAccountSyncModal();
        } else if (act === 'open-muse' && typeof global.openUrl === 'function') {
          global.openUrl('http://127.0.0.1:18610/');
        } else if (act === 'open-v1' && typeof global.openV1Gateway === 'function') {
          global.openV1Gateway();
        } else if (act === 'open-preflight' && typeof global.openPreflightModal === 'function') {
          global.openPreflightModal();
        } else if (act === 'dismiss-onboarding' && typeof global.dismissOnboardingBanner === 'function') {
          global.dismissOnboardingBanner();
        } else if (act === 'run-verify') {
          runReadonlyVerify('banner');
        } else if (act === 'open-manual-test') {
          openManualTestTrigger();
        }
      });
    }

    // 2) 快速接入面板只读验证卡片委托
    const v1Connect = doc.getElementById('v1PanelConnect');
    if (v1Connect && !v1Connect.__pgBound) {
      v1Connect.__pgBound = true;
      v1Connect.addEventListener('click', (ev) => {
        const target = ev.target && ev.target.closest ? ev.target.closest('[data-pg-action]') : null;
        if (!target) return;
        const act = target.getAttribute('data-pg-action');
        if (act === 'run-verify') {
          runReadonlyVerify('v1-connect');
        } else if (act === 'open-manual-test') {
          openManualTestTrigger();
        }
      });
    }

    // 3) 账号托管弹窗事件委托（点击与勾选）
    const accModal = doc.getElementById('accountSyncModal');
    if (accModal && !accModal.__pgBound) {
      accModal.__pgBound = true;
      accModal.addEventListener('click', (ev) => {
        const target = ev.target && ev.target.closest ? ev.target.closest('[data-pg-action]') : null;
        if (!target) return;
        const act = target.getAttribute('data-pg-action');
        const email = target.getAttribute('data-pg-email') || '';
        if (act === 'login' && typeof global.openSyncLogin === 'function') {
          global.openSyncLogin(email);
        } else if (act === 'sync-account' && typeof global.runSyncAccount === 'function') {
          global.runSyncAccount(email, target);
        } else if (act === 'delete-account' && typeof global.deleteSyncAccount === 'function') {
          global.deleteSyncAccount(email);
        } else if (act === 'retry-failed') {
          const targets = target.getAttribute('data-pg-targets') || '';
          retryFailedAccountSync(email, targets, target);
        } else if (act === 'retry-one') {
          const sid = target.getAttribute('data-pg-target') || '';
          retryFailedAccountSync(email, [sid], target);
        }
      });
      accModal.addEventListener('change', (ev) => {
        const input = ev.target;
        if (!input || !input.getAttribute) return;
        const flag = input.getAttribute('data-pg-flag');
        const email = input.getAttribute('data-pg-email');
        if (flag && email && typeof global.updateSyncFlag === 'function') {
          global.updateSyncFlag(email, flag, !!input.checked);
        }
      });
    }

    // 4) Escape 兜底：若焦点未落在确认框内时仍只关最上层释放确认框
    if (!doc.__pgReleaseEscBound) {
      doc.__pgReleaseEscBound = true;
      doc.addEventListener('keydown', (ev) => {
        if (ev.key === 'Escape' && state.releaseConfirmOpen) {
          ev.preventDefault();
          ev.stopPropagation();
          if (typeof ev.stopImmediatePropagation === 'function') ev.stopImmediatePropagation();
          if (!state.releaseInFlight) closeColabReleaseConfirm();
        }
      }, true);
    }
  }

  function installCompatibleWrappers() {
    // 1) applyState 后置通知（不破坏原有表渲染，仅更新新手引导和 Colab 三态）
    if (typeof global.applyState === 'function' && !global.applyState.__pgWrapped) {
      const origApply = global.applyState;
      const wrappedApply = function (d, forceRender) {
        const ret = origApply.apply(this, arguments);
        if (d) onStatusUpdate(d);
        return ret;
      };
      wrappedApply.__pgWrapped = true;
      global.applyState = wrappedApply;
    }

    // 2) renderAccountSyncState 升级为按网关同步详情 + 局部失败仅重试失败项
    if (typeof global.renderAccountSyncState === 'function' && !global.renderAccountSyncState.__pgWrapped) {
      const wrappedRenderAcc = function (st) {
        return renderAccountSync(st);
      };
      wrappedRenderAcc.__pgWrapped = true;
      global.renderAccountSyncState = wrappedRenderAcc;
    }

    // 3) renderColabModal 后置更新三态指示条
    if (typeof global.renderColabModal === 'function' && !global.renderColabModal.__pgWrapped) {
      const origRenderColab = global.renderColabModal;
      const wrappedRenderColab = function (c) {
        const ret = origRenderColab.apply(this, arguments);
        if (c) renderColabTriState(c);
        return ret;
      };
      wrappedRenderColab.__pgWrapped = true;
      global.renderColabModal = wrappedRenderColab;
    }

    // 4) stopAllColabSessions 走释放前确认框（标明会话数和影响，取消绝不发请求）
    if (typeof global.stopAllColabSessions === 'function' && !global.stopAllColabSessions.__pgWrapped) {
      state.origStopAllColab = global.stopAllColabSessions;
      const wrappedStop = function (emailOverride) {
        const em = typeof emailOverride === 'string' ? emailOverride : '';
        requestStopAllColabSessions(em, getDoc() && getDoc().activeElement);
      };
      wrappedStop.__pgWrapped = true;
      global.stopAllColabSessions = wrappedStop;
    }
  }

  // ==================== 五、显式接入点 API ====================

  function onStatusUpdate(statusData) {
    if (!statusData || typeof statusData !== 'object') return;
    state.statusSnapshot = statusData;
    if (statusData.colab) {
      state.colabSnapshot = statusData.colab;
    }
    renderOnboardingBanner();
    updateMainTableColabTriBadge(statusData);
    const doc = getDoc();
    if (doc && doc.getElementById('colabModal') && doc.getElementById('colabModal').classList.contains('show')) {
      renderColabTriState(state.colabSnapshot);
    }
  }

  function onPreflightUpdate(preflightData) {
    if (!preflightData || typeof preflightData !== 'object') return;
    state.preflightSnapshot = preflightData;
    renderOnboardingBanner();
  }

  function init() {
    if (state.initialized) return api;
    state.initialized = true;
    loadSkips();
    installCompatibleWrappers();
    bindDelegatedEvents();
    renderOnboardingBanner();
    renderV1ConnectVerifyBox();
    return api;
  }

  const api = {
    init,
    onStatusUpdate,
    onPreflightUpdate,
    computeOnboardingSteps,
    toggleOnboardingSkip,
    runReadonlyVerify,
    renderAccountSync,
    retryFailedAccountSync,
    classifyColabState,
    renderColab: renderColabTriState,
    requestStopAllColabSessions,
    confirmColabRelease,
    closeColabReleaseConfirm,
    getState() {
      return {
        skips: Object.assign({}, state.skips),
        verifyResult: state.verifyResult,
        releaseConfirmOpen: state.releaseConfirmOpen,
        releaseContext: state.releaseContext,
      };
    },
  };

  global.PrismGateAccess = api;

  const doc = getDoc();
  if (doc) {
    if (doc.readyState === 'loading') {
      doc.addEventListener('DOMContentLoaded', init, { once: true });
    } else {
      init();
    }
  }
})(typeof window !== 'undefined' ? window : globalThis);

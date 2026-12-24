# -*- coding: utf-8 -*-
"""首页可靠性与操作效率（第二批五项）行为单元测试。

通过 Node.js VM 沙箱直接执行真实 ui/app.js 源码，使用假数据验证：
1. 防误停确认弹窗（受影响服务、活动任务数、查询失败显示未知、默认焦点在取消）、防双击、连续两次断连提示与自动恢复；
2. 异常聚合与区分（人工停用、未知、故障离线、凭据异常、代理异常）及直达修复跳转，不自动重启/测试；
3. 统一键盘行为（弹窗栈、Esc 只关最上层、关闭还焦、未保存设置询问、原生开关与折叠控件）；
4. 摘要分别标注模型与自动路由、额度分来源与单位、顶栏唯一主按钮与线性图标契约；
5. 空闲刷新优化（收起暂停读日志、展开即拉、快速切换丢弃旧响应、数据不变不重绘主表）。
"""
import json
import re
import subprocess
import unittest
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[2]
UI_DIR = BASE_DIR / "ui"


NODE_HARNESS = r"""
const fs = require('fs');
const vm = require('vm');
const path = require('path');

const appJsPath = process.argv[1];
const code = fs.readFileSync(appJsPath, 'utf8');

class FakeClassList {
  constructor(initial = []) { this._set = new Set(initial); }
  add(...names) { names.forEach((n) => this._set.add(n)); }
  remove(...names) { names.forEach((n) => this._set.delete(n)); }
  contains(n) { return this._set.has(n); }
  toggle(n, force) {
    if (force === undefined) {
      if (this._set.has(n)) { this._set.delete(n); return false; }
      this._set.add(n); return true;
    }
    if (force) { this._set.add(n); return true; }
    this._set.delete(n); return false;
  }
}

class FakeElement {
  constructor(id = '', classes = [], dataset = {}, tagName = 'DIV') {
    this.id = id;
    this.tagName = tagName;
    this.classList = new FakeClassList(classes);
    this.dataset = Object.assign({}, dataset);
    this.attributes = {};
    this._textContent = '';
    this.innerHTML = '';
    this.style = {};
    this.disabled = false;
    this.hidden = false;
    this.value = '';
    this.checked = false;
    this.children = [];
    this.isConnected = true;
    this._doc = null;
  }
  set textContent(v) {
    this._textContent = String(v ?? '');
    this.innerHTML = this._textContent
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }
  get textContent() { return this._textContent; }
  setAttribute(k, v) { this.attributes[k] = String(v); }
  getAttribute(k) { return this.attributes[k] ?? null; }
  contains(el) {
    if (el === this) return true;
    return this.children.some((c) => c === el || (c.contains && c.contains(el)));
  }
  focus() {
    if (this._doc && !this.disabled) {
      this._doc.activeElement = this;
    }
  }
  querySelector(sel) {
    const all = this.querySelectorAll(sel);
    return all[0] || null;
  }
  querySelectorAll(sel) {
    // 简化匹配：返回容器内登记的子元素
    return this.children.filter((c) => {
      if (sel.includes('.modal-title')) return c.classList.contains('modal-title');
      return !c.disabled && !c.hidden;
    });
  }
}

function createHarness() {
  const elements = new Map();
  const doc = {
    visibilityState: 'visible',
    activeElement: null,
    documentElement: null,
    getElementById(id) { return elements.get(id) || null; },
    querySelectorAll(sel) {
      if (sel === '#logTabs .log-tab') return logTabs;
      if (sel === '.v1-tab') return [];
      if (sel === '.v1-panel') return [];
      if (sel === '#v1TaskFilterBar .v1-filter-btn') return [];
      return [];
    },
    createElement(tag) {
      const el = new FakeElement('', [], {}, String(tag || 'div').toUpperCase());
      el._doc = doc;
      return el;
    },
    addEventListener(ev, fn) {
      docListeners[ev] = docListeners[ev] || [];
      docListeners[ev].push(fn);
    },
  };

  const reg = (id, classes = [], dataset = {}, tagName = 'DIV') => {
    const el = new FakeElement(id, classes, dataset, tagName);
    el._doc = doc;
    elements.set(id, el);
    return el;
  };

  doc.documentElement = reg('html', [], {}, 'HTML');
  doc.documentElement.setAttribute('data-theme', 'dark');

  const docListeners = {};
  const intervals = new Map();
  let nextTimerId = 1;
  let fetchHandler = async () => ({ ok: true, status: 200, json: async () => ({ ok: true }) });

  // 注册核心首页元素
  reg('toast');
  reg('statPill');
  reg('btnThemeToggle', ['btn', 'btn-icon'], {}, 'BUTTON');
  reg('btnPreflight', ['btn'], {}, 'BUTTON');
  reg('btnPreflightText', [], {}, 'SPAN');
  reg('preflightBody');
  reg('btnAlertSettings', ['btn'], {}, 'BUTTON');
  reg('btnAccountSyncTop', ['btn'], {}, 'BUTTON');
  reg('btnV1Gateway', ['btn', 'btn-primary'], {}, 'BUTTON');
  reg('btnOpsMenu', ['btn'], {}, 'BUTTON');
  reg('opsMenuWrap');
  reg('opsDropdown');
  reg('btnBatchToggle', ['btn', 'btn-danger'], {}, 'BUTTON');
  reg('btnInspect', ['btn'], {}, 'BUTTON');
  reg('btnHealthSweep', ['btn'], {}, 'BUTTON');
  reg('btnTrimLogs', ['btn'], {}, 'BUTTON');
  reg('issuesMenuWrap');
  const pill = reg('btnIssuesPill', ['issue-pill'], {}, 'BUTTON');
  pill.hidden = true;
  reg('btnIssuesPillText', [], {}, 'SPAN');
  const issuesDd = reg('issuesDropdown', ['issues-dropdown']);
  issuesDd.hidden = true;
  reg('issuesList');
  const connBanner = reg('connectionBanner', ['connection-banner']);
  connBanner.hidden = true;
  reg('connectionBannerText');
  reg('btnRetryStatus', ['btn'], {}, 'BUTTON');
  reg('onboardingBanner');
  reg('kpiMem');
  reg('kpiCredits');
  reg('kpiColabCu');
  reg('kpiModels');
  reg('kpiAliases');
  reg('kpiWatchdog');
  reg('lastRefreshTime');
  reg('tbody');

  // 日志抽屉（默认收起）
  reg('logDrawer', ['log-drawer', 'collapsed']);
  reg('btnToggleLogDrawer', ['btn'], {}, 'BUTTON');
  reg('btnLogDrawerTitle', ['log-drawer-title-btn'], {}, 'BUTTON');
  reg('embeddedLogContent');
  reg('logFilterInput', [], {}, 'INPUT');
  reg('logErrorsOnly', [], {}, 'INPUT');
  const autoScroll = reg('logAutoScroll', [], {}, 'INPUT');
  autoScroll.checked = true;

  const logTabs = [
    reg('lt_ai', ['log-tab'], { sid: 'aistudio2api' }, 'BUTTON'),
    reg('lt_flow', ['log-tab', 'active'], { sid: 'flow2api' }, 'BUTTON'),
    reg('lt_mgr', ['log-tab'], { sid: 'manager' }, 'BUTTON'),
  ];

  // 弹窗与内部焦点控件
  const batchStopModal = reg('batchStopModal', ['overlay']);
  const batchStopTitle = reg('batchStopTitle', ['modal-title'], {}, 'SPAN');
  reg('batchStopServicesList');
  reg('batchStopActiveTasks');
  const btnCancelBatchStop = reg('btnCancelBatchStop', ['btn'], {}, 'BUTTON');
  const btnConfirmBatchStop = reg('btnConfirmBatchStop', ['btn', 'btn-danger'], {}, 'BUTTON');
  batchStopModal.children.push(batchStopTitle, btnCancelBatchStop, btnConfirmBatchStop);

  const alertSettingsModal = reg('alertSettingsModal', ['overlay']);
  const alertTitle = reg('alertSettingsTitle', ['modal-title'], {}, 'SPAN');
  reg('swWatchdog', ['switch', 'on'], {}, 'BUTTON');
  reg('swAllAutostart', ['switch'], {}, 'BUTTON');
  reg('swMgrAutostart', ['switch'], {}, 'BUTTON');
  reg('cfgProxyFieldWrap');
  const cfgProxyUrl = reg('cfgProxyUrl', [], {}, 'INPUT');
  reg('proxyDetectHint');
  const cfgNotifyEnabled = reg('cfgNotifyEnabled', [], {}, 'INPUT');
  cfgNotifyEnabled.checked = true;
  reg('cfgLowCreditWarn', [], {}, 'INPUT');
  reg('cfgCookieExpireDays', [], {}, 'INPUT');
  reg('cfgColabIdleStop', [], {}, 'INPUT');
  alertSettingsModal.children.push(alertTitle, cfgProxyUrl, cfgNotifyEnabled);

  const unsavedModal = reg('unsavedConfirmModal', ['overlay']);
  const unsavedTitle = reg('unsavedConfirmTitle', ['modal-title'], {}, 'SPAN');
  const btnKeep = reg('btnUnsavedKeepEditing', ['btn'], {}, 'BUTTON');
  const btnDiscard = reg('btnUnsavedDiscard', ['btn', 'btn-danger'], {}, 'BUTTON');
  const btnSaveClose = reg('btnUnsavedSaveClose', ['btn', 'btn-primary'], {}, 'BUTTON');
  unsavedModal.children.push(unsavedTitle, btnKeep, btnDiscard, btnSaveClose);

  const accountSyncModal = reg('accountSyncModal', ['overlay']);
  const asTitle = reg('accountSyncTitle', ['modal-title'], {}, 'SPAN');
  reg('accountSyncList');
  reg('btnSyncAllAccounts', ['btn'], {}, 'BUTTON');
  accountSyncModal.children.push(asTitle);

  const v1Overlay = reg('v1Overlay', ['overlay']);
  const v1Title = reg('v1ModalTitle', ['modal-title'], {}, 'SPAN');
  v1Overlay.children.push(v1Title);
  reg('v1BaseUrl');
  reg('v1ApiKey', [], { masked: 'true' });
  reg('btnToggleV1Key', ['btn'], {}, 'BUTTON');
  reg('v1ConnectError').hidden = true;
  reg('v1MonitorError').hidden = true;

  const sandbox = {
    console,
    Math,
    Date,
    Number,
    String,
    Boolean,
    Array,
    Object,
    Map,
    Set,
    JSON,
    Promise,
    Error,
    AbortController: typeof AbortController !== 'undefined' ? AbortController : undefined,
    queueMicrotask: (fn) => fn(),
    encodeURIComponent,
    document: doc,
    localStorage: {
      _m: {},
      getItem(k) { return this._m[k] ?? null; },
      setItem(k, v) { this._m[k] = String(v); },
    },
    navigator: { clipboard: { async writeText() {} } },
    confirm: () => true,
    setTimeout: () => nextTimerId++,
    clearTimeout: () => {},
    setInterval: (fn, ms) => {
      const id = nextTimerId++;
      intervals.set(id, { fn, ms });
      return id;
    },
    clearInterval: (id) => { intervals.delete(id); },
    fetch: (url, opts) => fetchHandler(url, opts),
  };
  sandbox.window = sandbox;
  sandbox.window.addEventListener = () => {};

  const initialFetchUrls = [];
  fetchHandler = async (url) => {
    initialFetchUrls.push(url);
    if (url === '/api/status') {
      return { ok: true, status: 200, json: async () => makeStatusPayload() };
    }
    if (url === '/api/preflight') {
      return { ok: true, status: 200, json: async () => ({ ok: true, summary: { pass: 5, warn: 0, error: 0 }, checks: [] }) };
    }
    return { ok: true, status: 200, json: async () => ({ ok: true }) };
  };

  const ctx = vm.createContext(sandbox);
  vm.runInContext(code, ctx, { filename: path.basename(appJsPath) });

  return {
    sandbox,
    doc,
    elements,
    intervals,
    docListeners,
    initialFetchUrls,
    evalExpr(expr) { return vm.runInContext(expr, ctx); },
    setFetch(fn) { fetchHandler = fn; },
    dispatchKeydown(key, extra = {}) {
      let prevented = false;
      const ev = Object.assign({ key, shiftKey: false, preventDefault() { prevented = true; } }, extra);
      for (const fn of (docListeners.keydown || [])) fn(ev);
      return prevented;
    },
    fireAllIntervals() {
      for (const item of Array.from(intervals.values())) item.fn();
    },
  };
}

function makeStatusPayload(overrides = {}) {
  return Object.assign({
    seq: 1,
    timestamp: '13:05:00',
    running_count: 2,
    total_count: 2,
    all_autostart: true,
    manager_autostart: false,
    watchdog_enabled: true,
    total_watchdog_restarts: 0,
    proxy_url: 'http://127.0.0.1:7897',
    total_log_mb: 1.2,
    model_total: 121,
    model_alias_count: 7,
    services: [
      {
        id: 'aistudio2api',
        name: 'AIStudio2API',
        port: 2048,
        admin_url: 'http://127.0.0.1:2048/',
        running: true,
        user_stopped: false,
        pid: 1001,
        mem_mb: 32.5,
        autostart: true,
        account: { state: 'ok', summary: '2 个正常账号', detail: '' },
      },
      {
        id: 'flow2api',
        name: 'Flow2API',
        port: 8009,
        admin_url: 'http://127.0.0.1:8009/manage',
        running: true,
        user_stopped: false,
        pid: 1002,
        mem_mb: 68.0,
        autostart: true,
        account: { state: 'ok', summary: '正常 · 320 积分', credits: 320, detail: '' },
      },
    ],
    colab: {
      installed: true,
      authenticated: true,
      active_sessions: 0,
      state: 'ok',
      summary: '已授权 · 12.50 CU',
      total_cu_text: '12.50 CU',
    },
  }, overrides);
}

function assert(cond, msg) {
  if (!cond) throw new Error('ASSERTION FAILED: ' + msg);
}

async function runTests() {
  const passed = [];
  async function test(name, fn) {
    await fn();
    passed.push(name);
  }

  // 1. 第 1 项：全部停止二次确认、默认焦点在取消、查询失败未知、双击保护、两次断连横幅与恢复
  await test('batch_stop_confirm_disconnect_recovery_and_double_click', async () => {
    const h = createHarness();
    await new Promise((r) => setTimeout(r, 15));

    const batchCalls = [];
    let statsFail = false;
    let statusMode = 'ok';
    let resolveBatch = null;

    h.setFetch(async (url, opts) => {
      if (url === '/api/v1-gateway/stats') {
        if (statsFail) return { ok: false, status: 503, json: async () => ({ ok: false }) };
        return { ok: true, status: 200, json: async () => ({ ok: true, stats: { active_tasks: 3 } }) };
      }
      if (url === '/api/batch') {
        const body = JSON.parse((opts && opts.body) || '{}');
        batchCalls.push(body.action);
        await new Promise((r) => { resolveBatch = r; });
        return { ok: true, status: 200, json: async () => ({ ok: true, message: 'ok', status: makeStatusPayload({ running_count: 0 }) }) };
      }
      if (url === '/api/status') {
        if (statusMode === 'fail') throw new Error('network down');
        return { ok: true, status: 200, json: async () => makeStatusPayload({ timestamp: '13:06:10' }) };
      }
      return { ok: true, status: 200, json: async () => ({ ok: true }) };
    });

    // 点全部停止 -> 弹出确认窗，不直接发 stop_all，默认焦点在取消，列出受影响服务与活动任务数
    await h.sandbox.toggleAllRunning();
    assert(batchCalls.length === 0, 'toggleAllRunning must NOT send stop_all directly');
    assert(h.elements.get('batchStopModal').classList.contains('show'), 'batchStopModal must be shown');
    assert(h.doc.activeElement === h.elements.get('btnCancelBatchStop'), 'default focus must be Cancel button');
    assert(h.elements.get('batchStopServicesList').innerHTML.includes('AIStudio2API'), 'affected services must be listed');
    assert(h.elements.get('batchStopActiveTasks').textContent.includes('3'), 'active task count must be shown');

    // 关闭弹窗，改模拟活动任务查询失败 -> 显示“未知”
    h.sandbox.closeModal('batchStopModal');
    statsFail = true;
    await h.sandbox.toggleAllRunning();
    assert(h.elements.get('batchStopActiveTasks').textContent.includes('未知'), 'failed active task query must show 未知');

    // 双击确认全部停止 -> 只发 1 次 stop_all
    const p1 = h.sandbox.confirmBatchStop();
    const p2 = h.sandbox.confirmBatchStop();
    assert(batchCalls.length === 1 && batchCalls[0] === 'stop_all', 'double click confirm must send stop_all only once');
    resolveBatch();
    await Promise.all([p1, p2]);

    // 恢复为全部运行态，模拟状态连续失败：第 1 次不断连，第 2 次显示断连横幅并禁用批量开关
    h.sandbox.applyState(makeStatusPayload({ timestamp: '13:05:30' }), true);
    statusMode = 'fail';
    await h.sandbox.pollStatus({ manual: true });
    assert(h.elements.get('connectionBanner').hidden === true, 'single failure should not show disconnect banner');
    await h.sandbox.pollStatus({ manual: true });
    assert(h.elements.get('connectionBanner').hidden === false, '2 consecutive failures must show disconnect banner');
    assert(h.elements.get('connectionBannerText').textContent.includes('连接中断 · 最后更新于'), 'banner text format');
    assert(h.elements.get('btnBatchToggle').disabled === true, 'batch toggle disabled while disconnected');
    assert(h.elements.get('swAllAutostart').disabled === true, 'all-autostart switch disabled while disconnected');

    // 断连状态下调用 toggleAllRunning 不得发任何请求或弹窗
    await h.sandbox.toggleAllRunning();
    assert(batchCalls.length === 1, 'disconnected toggleAllRunning must not send stop_all');
    assert(!h.elements.get('batchStopModal').classList.contains('show'), 'disconnected must not open stop modal');

    // 恢复后自动解除
    statusMode = 'ok';
    await h.sandbox.pollStatus({ manual: true });
    assert(h.elements.get('connectionBanner').hidden === true, 'banner must hide after recovery');
    assert(h.elements.get('btnBatchToggle').disabled === false, 'batch toggle re-enabled after recovery');
  });

  // 2. 第 2 项：异常聚合、区分人工停用/未知/故障、直达跳转且不自动重启
  await test('issues_classification_and_direct_navigation', async () => {
    const h = createHarness();
    await new Promise((r) => setTimeout(r, 15));

    const actionCalls = [];
    h.setFetch(async (url) => {
      if (url === '/api/action') actionCalls.push(url);
      if (url === '/api/preflight') {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            ok: true,
            summary: { pass: 4, warn: 1, error: 0 },
            checks: [{ id: 'proxy', name: '本地代理连通性', status: 'warn', detail: '127.0.0.1:7897 不可达' }],
          }),
        };
      }
      if (url === '/api/account-sync') {
        return { ok: true, status: 200, json: async () => ({ ok: true, state: { chrome_available: true, accounts: [] } }) };
      }
      return { ok: true, status: 200, json: async () => ({ ok: true }) };
    });

    // 无异常时隐藏 pill
    h.sandbox.applyState(makeStatusPayload(), true);
    assert(h.elements.get('btnIssuesPill').hidden === true, 'pill hidden when no issues');

    // 构造混合状态：人工停用 + 未知停机 + 故障离线 + 凭据过期 + 代理异常
    await h.sandbox.refreshPreflight(true);
    h.sandbox.applyState(makeStatusPayload({
      running_count: 2,
      total_count: 5,
      services: [
        { id: 'aistudio2api', name: 'AIStudio2API', port: 2048, running: true, user_stopped: false, account: { state: 'ok', summary: '正常' } },
        { id: 'gemini2api', name: 'Gemini2API', port: 8007, running: false, user_stopped: true, account: { state: 'err', summary: '离线' } },
        { id: 'flowmusic2api', name: 'FlowMusic2API', port: 8008, running: false, account: { state: 'unknown', summary: '检测中' } },
        { id: 'flow2api', name: 'Flow2API', port: 8009, running: false, user_stopped: false, account: { state: 'ok', summary: '正常' } },
        { id: 'vids2api', name: 'Vids2API', port: 8687, running: true, user_stopped: false, account: { state: 'err', summary: '凭据过期', email: 'demo@example.test' } },
      ],
    }), true);

    const issues = h.evalExpr('collectHomeIssues(stateData, lastPreflightData)');
    const types = issues.map((x) => `${x.type}:${x.serviceId || ''}`).sort();
    assert(issues.length === 3, 'expected 3 issues (proxy, flow2api down, vids2api cred), got ' + JSON.stringify(types));
    assert(h.elements.get('btnIssuesPill').hidden === false, 'pill must show when issues exist');
    assert(h.elements.get('btnIssuesPillText').textContent === '需处理 3 项', 'pill text must show count 3');

    // 点击代理异常 -> 打开设置并聚焦代理输入框
    h.sandbox.handleHomeIssueAction('proxy');
    assert(h.elements.get('alertSettingsModal').classList.contains('show'), 'proxy issue opens settings modal');
    assert(h.doc.activeElement === h.elements.get('cfgProxyUrl'), 'proxy issue focuses proxy input');
    h.sandbox.closeModal('alertSettingsModal', { force: true });

    // 点击凭据异常 -> 打开账号托管弹窗
    h.sandbox.handleHomeIssueAction('cred:vids2api');
    assert(h.elements.get('accountSyncModal').classList.contains('show'), 'cred issue opens account sync modal');
    h.sandbox.closeModal('accountSyncModal', { force: true });

    // 点击服务离线 -> 不自动调用 /api/action 重启
    h.sandbox.handleHomeIssueAction('down:flow2api');
    assert(actionCalls.length === 0, 'handling service_down must NOT auto-restart service');
  });

  // 3. 第 3 项：未保存设置询问、Esc 只关最上层、关闭后还焦
  await test('unsaved_settings_guard_esc_top_only_and_focus_restore', async () => {
    const h = createHarness();
    await new Promise((r) => setTimeout(r, 15));

    const opener = h.elements.get('btnAlertSettings');
    opener.focus();
    h.sandbox.openAlertSettingsModal();
    assert(h.elements.get('alertSettingsModal').classList.contains('show'), 'settings modal opened');

    // 修改代理地址产生脏状态
    h.elements.get('cfgProxyUrl').value = 'http://127.0.0.1:9999';

    // 按 Esc -> 触发未保存确认弹窗，设置弹窗仍在
    h.dispatchKeydown('Escape');
    assert(h.elements.get('unsavedConfirmModal').classList.contains('show'), 'unsaved confirm modal must open');
    assert(h.elements.get('alertSettingsModal').classList.contains('show'), 'settings modal must stay open underneath');
    assert(h.doc.activeElement === h.elements.get('btnUnsavedKeepEditing'), 'keep editing is default focus');

    // 再次按 Esc -> 只关闭最上层 unsavedConfirmModal，设置弹窗仍打开
    h.dispatchKeydown('Escape');
    assert(!h.elements.get('unsavedConfirmModal').classList.contains('show'), 'top unsaved modal closed by Esc');
    assert(h.elements.get('alertSettingsModal').classList.contains('show'), 'underlying settings modal stays open');

    // 再次尝试关闭并选择放弃修改 -> 两层关闭且还焦给 opener
    h.sandbox.closeModal('alertSettingsModal');
    assert(h.elements.get('unsavedConfirmModal').classList.contains('show'), 're-prompted on dirty close');
    h.sandbox.discardUnsavedModalChanges();
    assert(!h.elements.get('alertSettingsModal').classList.contains('show'), 'settings modal closed after discard');
    assert(h.doc.activeElement === opener, 'focus restored to opener button');
  });

  // 4. 第 4 项：摘要分别标注模型与自动路由，额度注明来源不合并不同单位
  await test('summary_models_aliases_and_separate_credit_units', async () => {
    const h = createHarness();
    await new Promise((r) => setTimeout(r, 15));
    h.sandbox.applyState(makeStatusPayload({ model_total: 121, model_alias_count: 7 }), true);

    assert(h.elements.get('kpiModels').textContent === '121 个', 'kpiModels shows concrete model count');
    assert(h.elements.get('kpiAliases').textContent === '7 条', 'kpiAliases shows alias count separately');
    assert(h.elements.get('kpiCredits').textContent.includes('Flow 积分 320'), 'credits states Flow source');
    assert(!h.elements.get('kpiCredits').textContent.includes('CU'), 'credits must NOT merge CU unit');
    assert(h.elements.get('kpiColabCu').textContent === '12.50 CU', 'Colab CU rendered in dedicated item');
  });

  // 5. 第 5 项：收起不读日志、展开即拉、快速切换丢弃旧响应、数据不变不重绘主表
  await test('idle_log_pause_stale_log_discard_and_table_no_redraw_on_same_data', async () => {
    const h = createHarness();
    await new Promise((r) => setTimeout(r, 15));

    // 初始化后日志抽屉默认收起，绝对不能发过 /api/logs
    assert(!h.initialFetchUrls.some((u) => u.startsWith('/api/logs')), 'collapsed drawer must NOT fetch /api/logs on init');

    const logRequests = [];
    let resolveSlowAiLog = null;
    h.setFetch(async (url) => {
      if (url.startsWith('/api/logs')) {
        logRequests.push(url);
        if (url.includes('aistudio2api')) {
          await new Promise((r) => { resolveSlowAiLog = r; });
          return { ok: true, status: 200, json: async () => ({ ok: true, text: 'STALE AISTUDIO LOG' }) };
        }
        return { ok: true, status: 200, json: async () => ({ ok: true, text: 'FRESH FLOW LOG' }) };
      }
      if (url === '/api/status') {
        return { ok: true, status: 200, json: async () => makeStatusPayload() };
      }
      return { ok: true, status: 200, json: async () => ({ ok: true }) };
    });

    // 收起状态下即使定时器触发，也绝不请求 /api/logs
    h.fireAllIntervals();
    await new Promise((r) => setTimeout(r, 10));
    assert(logRequests.length === 0, 'collapsed drawer must make 0 log requests on intervals');

    // 展开日志抽屉 -> 立即拉取
    h.sandbox.toggleLogDrawer(true);
    await new Promise((r) => setTimeout(r, 10));
    assert(logRequests.length === 1, 'opening drawer fetches log immediately');

    // 快速切换 aistudio2api (慢) -> flow2api (快)，最后放行慢响应 -> 绝不串显
    const pSlow = h.sandbox.selectLogTab('aistudio2api', true);
    await h.sandbox.selectLogTab('flow2api', true);
    assert(h.elements.get('embeddedLogContent').textContent === 'FRESH FLOW LOG', 'current service log displayed');
    resolveSlowAiLog();
    await pSlow;
    assert(h.elements.get('embeddedLogContent').textContent === 'FRESH FLOW LOG', 'stale log from previous tab must be discarded');

    // 收起后停止拉取
    const reqCountBeforeCollapse = logRequests.length;
    h.sandbox.toggleLogDrawer(false);
    h.fireAllIntervals();
    await new Promise((r) => setTimeout(r, 10));
    assert(logRequests.length === reqCountBeforeCollapse, 'collapsing drawer stops log polling');

    // 仅在数据变化时重绘主表
    const payload = makeStatusPayload();
    h.sandbox.applyState(payload, true);
    const mutationsBefore = h.evalExpr('tableDomMutationCount');
    assert(typeof mutationsBefore === 'number' && mutationsBefore > 0, 'tableDomMutationCount should be positive number');
    h.sandbox.applyState(makeStatusPayload(), false);
    h.sandbox.applyState(makeStatusPayload(), false);
    const mutationsAfterSame = h.evalExpr('tableDomMutationCount');
    assert(mutationsAfterSame === mutationsBefore, 'identical status payload must NOT redraw main table');

    // 数据变化时才触发更新
    const changedPayload = makeStatusPayload();
    changedPayload.services[0].mem_mb = 99.9;
    h.sandbox.applyState(changedPayload, false);
    const mutationsAfterDiff = h.evalExpr('tableDomMutationCount');
    assert(mutationsAfterDiff === mutationsBefore + 1, 'changed status payload must update main table once');
  });

  console.log(JSON.stringify({ ok: true, passed }));
}

runTests().catch((err) => {
  console.error(err && err.stack ? err.stack : String(err));
  process.exit(1);
});
"""


class HomeBatch2BehaviorUnitTests(unittest.TestCase):
    def test_app_js_home_batch2_behaviors(self):
        proc = subprocess.run(
            ["node", "-e", NODE_HARNESS, str(UI_DIR / "app.js")],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=20,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            msg=f"Node 第二批行为单测失败:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )
        payload = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertTrue(payload.get("ok"))
        self.assertEqual(
            set(payload.get("passed", [])),
            {
                "batch_stop_confirm_disconnect_recovery_and_double_click",
                "issues_classification_and_direct_navigation",
                "unsaved_settings_guard_esc_top_only_and_focus_restore",
                "summary_models_aliases_and_separate_credit_units",
                "idle_log_pause_stale_log_discard_and_table_no_redraw_on_same_data",
            },
        )

    def test_html_and_css_batch2_contracts_and_compat_ids(self):
        html = (UI_DIR / "index.html").read_text(encoding="utf-8")
        css = (UI_DIR / "style.css").read_text(encoding="utf-8")

        # 1. 原有关键 DOM ID 全部保留（兼容第三批）
        required_ids = (
            "statPill",
            "btnAccountSyncTop",
            "btnV1Gateway",
            "btnAlertSettings",
            "btnPreflight",
            "btnThemeToggle",
            "btnOpsMenu",
            "opsDropdown",
            "btnBatchToggle",
            "btnInspect",
            "btnHealthSweep",
            "btnTrimLogs",
            "onboardingBanner",
            "kpiMem",
            "kpiCredits",
            "kpiColabCu",
            "kpiModels",
            "kpiAliases",
            "kpiWatchdog",
            "lastRefreshTime",
            "tbody",
            "logDrawer",
            "logTabs",
            "btnToggleLogDrawer",
            "embeddedLogContent",
            "swWatchdog",
            "swAllAutostart",
            "swMgrAutostart",
            "cfgProxyUrl",
            "btnIssuesPill",
            "issuesDropdown",
            "connectionBanner",
            "batchStopModal",
            "btnCancelBatchStop",
            "btnConfirmBatchStop",
            "unsavedConfirmModal",
        )
        for dom_id in required_ids:
            self.assertIn(f'id="{dom_id}"', html, f"index.html 缺少必要 DOM ID: {dom_id}")

        # 2. 不再存在非原生 <div class="switch">
        self.assertNotRegex(html, r'<div[^>]+class="[^"]*\bswitch\b', "设置页开关应改为原生 button[role=switch]")

        # 3. 顶栏主按钮仅保留聚合网关（btn-primary）
        topbar_match = re.search(r'<div class="top-actions">(.*?)</div>\s*</div>', html, re.S)
        self.assertIsNotNone(topbar_match)
        topbar_html = topbar_match.group(1)
        primary_btns = re.findall(r'class="[^"]*\bbtn-primary\b[^"]*"', topbar_html)
        self.assertEqual(len(primary_btns), 1, f"顶栏主按钮应仅保留聚合网关，实际找到 {len(primary_btns)} 个")
        self.assertIn('class="btn btn-primary" id="btnV1Gateway"', topbar_html)

        # 4. 不应存在旧版窄屏隐藏状态列/操作列的错误规则
        self.assertNotIn("th:nth-child(2), td:nth-child(2)", css)
        self.assertNotIn("th:nth-child(5), td:nth-child(5)", css)


if __name__ == "__main__":
    unittest.main()

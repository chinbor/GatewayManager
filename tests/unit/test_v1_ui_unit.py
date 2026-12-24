# -*- coding: utf-8 -*-
"""聚合网关 UI（快速接入 & 调用监控）行为单元测试。

通过 Node.js VM 沙箱直接执行真实 ui/app.js 源码，结合可控 DOM、Fetch、
剪贴板与虚拟定时器对核心交互逻辑做行为级断言（零网络/零浏览器依赖）。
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
  constructor(initial = []) {
    this._set = new Set(initial);
  }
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
  constructor(id = '', classes = [], dataset = {}) {
    this.id = id;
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
  contains() { return false; }
}

function createHarness() {
  const elements = new Map();
  const reg = (id, classes = [], dataset = {}) => {
    const el = new FakeElement(id, classes, dataset);
    elements.set(id, el);
    return el;
  };

  // 基础全局元素
  reg('toast');
  reg('btnThemeToggle');
  reg('btnPreflight');
  reg('preflightBody');
  reg('embeddedLogContent');
  reg('tbody');
  reg('statPill');
  reg('v1Overlay');
  reg('v1BaseUrl');
  reg('v1ApiKey', [], { masked: 'true' });
  reg('btnCopyV1BaseUrl');
  reg('btnCopyV1ApiKey');
  reg('btnToggleV1Key');
  reg('v1AuthState');
  reg('v1Concurrency');
  reg('v1ModelTotal');
  reg('v1ConnectError').hidden = true;
  reg('v1ConnectErrorText');
  reg('v1Examples');
  reg('v1Endpoints');
  reg('v1CatFilter');
  reg('v1TierFilter');
  reg('v1ModelSearch');
  reg('v1OnlyRecommended').checked = true;
  reg('v1ModelList');
  reg('v1PanelConnect', ['v1-panel', 'active']);
  reg('v1PanelEndpoints', ['v1-panel']);
  reg('v1PanelModels', ['v1-panel']);
  reg('v1PanelMonitor', ['v1-panel']);
  reg('v1StatTotal');
  reg('v1StatRate');
  reg('v1StatLatency');
  reg('v1StatActive');
  reg('v1MonitorError').hidden = true;
  reg('v1MonitorErrorText');
  reg('v1TaskCountAll');
  reg('v1TaskCountActive');
  reg('v1TaskCountFailed');
  reg('v1TaskCountDone');
  reg('v1TaskList');
  reg('v1RecentCalls');
  reg('btnRefreshV1Monitor');
  reg('btnResetV1Stats');
  reg('colabPresetModelId').textContent = 'colab/rmbg';

  const v1Tabs = [
    new FakeElement('', ['v1-tab', 'active'], { tab: 'connect' }),
    new FakeElement('', ['v1-tab'], { tab: 'endpoints' }),
    new FakeElement('', ['v1-tab'], { tab: 'models' }),
    new FakeElement('', ['v1-tab'], { tab: 'monitor' }),
  ];
  const v1Panels = [
    elements.get('v1PanelConnect'),
    elements.get('v1PanelEndpoints'),
    elements.get('v1PanelModels'),
    elements.get('v1PanelMonitor'),
  ];
  const filterBtns = [
    new FakeElement('', ['v1-filter-btn', 'active'], { filter: 'all' }),
    new FakeElement('', ['v1-filter-btn'], { filter: 'active' }),
    new FakeElement('', ['v1-filter-btn'], { filter: 'failed' }),
    new FakeElement('', ['v1-filter-btn'], { filter: 'done' }),
  ];

  const docListeners = {};
  const clipboardWrites = [];
  const intervals = new Map();
  let nextTimerId = 1;
  let fetchHandler = async () => ({ ok: true, status: 200, json: async () => ({ ok: true }) });

  const document = {
    visibilityState: 'visible',
    documentElement: new FakeElement('html'),
    getElementById(id) { return elements.get(id) || null; },
    querySelectorAll(sel) {
      if (sel === '.v1-tab') return v1Tabs;
      if (sel === '.v1-panel') return v1Panels;
      if (sel === '#v1TaskFilterBar .v1-filter-btn') return filterBtns;
      return [];
    },
    createElement(tag) { return new FakeElement(tag); },
    addEventListener(ev, fn) {
      docListeners[ev] = docListeners[ev] || [];
      docListeners[ev].push(fn);
    },
  };
  document.documentElement.setAttribute('data-theme', 'dark');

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
    encodeURIComponent,
    document,
    localStorage: {
      _m: {},
      getItem(k) { return this._m[k] ?? null; },
      setItem(k, v) { this._m[k] = String(v); },
    },
    navigator: {
      clipboard: {
        async writeText(txt) { clipboardWrites.push(String(txt)); },
      },
    },
    confirm: () => true,
    setTimeout: (fn) => { return nextTimerId++; },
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

  vm.runInNewContext(code, sandbox, { filename: path.basename(appJsPath) });

  // 清除 app.js 初始化时启动的全局 pollStatus/refreshEmbeddedLog interval，便于单独观测监控定时器
  intervals.clear();

  return {
    sandbox,
    elements,
    v1Tabs,
    filterBtns,
    clipboardWrites,
    intervals,
    docListeners,
    setFetch(fn) { fetchHandler = fn; },
    fireIntervals() {
      for (const item of Array.from(intervals.values())) {
        item.fn();
      }
    },
  };
}

function assert(cond, msg) {
  if (!cond) throw new Error('ASSERTION FAILED: ' + msg);
}

async function runTests() {
  const results = [];
  async function test(name, fn) {
    await fn();
    results.push(name);
  }

  // 1. 脱敏函数与快速接入页显隐/复制/切页/关闭再开/加载失败不复制旧值
  await test('connect_mask_reveal_copy_and_failure_isolation', async () => {
    const h = createHarness();
    const FAKE_KEY = 'demo-fake-key-alpha-987654';
    const FAKE_BASE = 'http://127.0.0.1:18999/v1';

    assert(!h.sandbox.maskV1ApiKey(FAKE_KEY).includes(FAKE_KEY), 'mask should hide full key');
    assert(h.sandbox.maskV1ApiKey('abcd') === '••••••••', 'short key should fully mask');
    assert(h.sandbox.maskV1ApiKey('') === '—', 'empty key should show em-dash');

    let gatewayShouldFail = false;
    h.setFetch(async (url) => {
      if (url === '/api/v1-gateway') {
        if (gatewayShouldFail) {
          return { ok: false, status: 500, json: async () => ({ ok: false, message: 'server error' }) };
        }
        return {
          ok: true,
          status: 200,
          json: async () => ({
            ok: true,
            gateway: {
              openai_base_url: FAKE_BASE,
              api_key: FAKE_KEY,
              auth_required: true,
              max_concurrent: 6,
              model_total: 42,
              endpoints: [{ method: 'GET', path: '/v1/models', desc: 'models' }],
            },
          }),
        };
      }
      if (url === '/v1/models') {
        return { ok: true, status: 200, json: async () => ({ data: [] }) };
      }
      return { ok: true, status: 200, json: async () => ({ ok: true }) };
    });

    await h.sandbox.openV1Gateway();
    const keyEl = h.elements.get('v1ApiKey');
    const exEl = h.elements.get('v1Examples');
    const toggleBtn = h.elements.get('btnToggleV1Key');

    // 默认脱敏：API Key 与全部示例均不得露出完整假 Key
    assert(keyEl.dataset.masked === 'true', 'key should be masked by default');
    assert(!keyEl.textContent.includes(FAKE_KEY), 'v1ApiKey text must not contain real key');
    assert(!exEl.innerHTML.includes(FAKE_KEY), 'examples html must not contain real key by default');
    assert(toggleBtn.getAttribute('aria-pressed') === 'false', 'toggle button aria-pressed false');

    // 脱敏状态下仍可一键复制真实 API Key 与完整可用命令
    await h.sandbox.copyV1Field('v1ApiKey');
    assert(h.clipboardWrites[h.clipboardWrites.length - 1] === FAKE_KEY, 'copy api key must copy real value');
    await h.sandbox.copyV1Code(1);
    const copiedCmd = h.clipboardWrites[h.clipboardWrites.length - 1];
    assert(copiedCmd.includes(FAKE_KEY) && copiedCmd.includes(FAKE_BASE + '/models'), 'copy example must copy real runnable command');

    // 切换显示 -> 露出明文
    h.sandbox.toggleV1KeyReveal();
    assert(keyEl.dataset.masked === 'false', 'key should be unmasked after toggle');
    assert(keyEl.textContent === FAKE_KEY, 'key text should equal real key when revealed');
    assert(exEl.innerHTML.includes(FAKE_KEY), 'examples should show real key when revealed');
    assert(toggleBtn.getAttribute('aria-pressed') === 'true', 'toggle aria-pressed true');

    // 切页后重新隐藏
    h.sandbox.switchV1Tab('endpoints');
    assert(keyEl.dataset.masked === 'true', 'switching tab must re-mask key');
    assert(!keyEl.textContent.includes(FAKE_KEY), 'switching tab must clear visible real key');
    assert(!exEl.innerHTML.includes(FAKE_KEY), 'switching tab must re-mask examples');

    // 切回后再次展开 -> 关闭再开必须重新隐藏
    h.sandbox.switchV1Tab('connect');
    assert(keyEl.dataset.masked === 'true', 'returning to connect must stay masked');
    h.sandbox.toggleV1KeyReveal();
    assert(keyEl.dataset.masked === 'false', 're-reveal works');
    h.sandbox.closeV1Gateway();
    assert(keyEl.dataset.masked === 'true', 'close must re-mask immediately');
    await h.sandbox.openV1Gateway();
    assert(keyEl.dataset.masked === 'true', 're-open must default to masked');

    // 加载失败不可复制旧值
    gatewayShouldFail = true;
    const beforeCount = h.clipboardWrites.length;
    await h.sandbox.refreshV1Gateway();
    assert(h.elements.get('v1ConnectError').hidden === false, 'error banner must be shown on failure');
    assert(h.elements.get('btnCopyV1ApiKey').disabled === true, 'copy api key button must be disabled on failure');
    assert(h.elements.get('btnCopyV1BaseUrl').disabled === true, 'copy base url button must be disabled on failure');
    assert(h.elements.get('btnToggleV1Key').disabled === true, 'toggle button must be disabled on failure');
    assert(exEl.innerHTML === '', 'examples should be cleared on failure');

    await h.sandbox.copyV1Field('v1ApiKey');
    await h.sandbox.copyV1Field('v1BaseUrl');
    await h.sandbox.copyV1Code(0);
    assert(h.clipboardWrites.length === beforeCount, 'clipboard must NOT receive stale value after load failure');

    // Colab 预设复制仍兼容
    await h.sandbox.copyV1Field('colabPresetModelId');
    assert(h.clipboardWrites[h.clipboardWrites.length - 1] === 'colab/rmbg', 'non-v1 copyV1Field remains compatible');
  });

  // 2. 监控页：零调用破折号、50条先筛选再展示、中文状态、失败优先错误、复制完整ID
  await test('monitor_zero_rate_filter_50_cn_status_error_priority_and_copy_id', async () => {
    const h = createHarness();
    const tasks50 = [];
    for (let i = 0; i < 25; i++) {
      tasks50.push({
        id: `task-done-${String(i).padStart(2, '0')}-full-identifier-xyz`,
        kind: 'image',
        status: 'succeeded',
        service: 'aistudio2api',
        model: 'img-pro',
        prompt_preview: `ok prompt ${i}`,
      });
    }
    tasks50.push({
      id: 'task-failed-26-full-identifier-999999',
      kind: 'video',
      status: 'failed',
      service: 'flow2api',
      model: 'veo-3',
      prompt_preview: 'a sunset over mountains',
      error: '上游网关返回 429 限流错误',
    });
    tasks50.push({
      id: 'task-proc-27-full-identifier-888888',
      kind: 'audio',
      status: 'processing',
      service: 'flowmusic2api',
      model: 'lyria-2',
      prompt_preview: 'lo-fi piano beat',
    });
    tasks50.push({
      id: 'task-queue-28-full-identifier-777777',
      kind: 'image',
      status: 'queued',
      service: 'muse2api',
      model: 'muse-img',
      prompt_preview: 'cyberpunk street',
    });
    tasks50.push({
      id: 'task-cancel-29-full-identifier-666666',
      kind: 'video',
      status: 'cancelled',
      service: 'flow2api',
      model: 'veo-3',
      prompt_preview: 'cancelled prompt',
      error: '用户已取消',
    });

    h.setFetch(async (url) => {
      if (url === '/api/v1-gateway/stats') {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            ok: true,
            stats: { total: 0, success_rate: 100, avg_latency_ms: 0, active_tasks: 2, recent: [] },
          }),
        };
      }
      if (url.startsWith('/api/v1-gateway/tasks')) {
        return { ok: true, status: 200, json: async () => ({ ok: true, tasks: tasks50 }) };
      }
      return { ok: true, status: 200, json: async () => ({ ok: true }) };
    });

    h.elements.get('v1Overlay').classList.add('show');
    h.sandbox.switchV1Tab('monitor');
    await new Promise((r) => setTimeout(r, 10));

    // 零调用成功率必须为破折号
    assert(h.elements.get('v1StatTotal').textContent === '0', 'total should be 0');
    assert(h.elements.get('v1StatRate').textContent === '—', 'zero-call success rate must be em-dash');

    // 计数正确（总共 29，进行中 2，失败 1，已完成/取消 26）
    assert(h.elements.get('v1TaskCountAll').textContent === '29', 'all count');
    assert(h.elements.get('v1TaskCountActive').textContent === '2', 'active count');
    assert(h.elements.get('v1TaskCountFailed').textContent === '1', 'failed count');
    assert(h.elements.get('v1TaskCountDone').textContent === '26', 'done count');

    // 先筛选再展示：第 26 条失败任务在筛选「失败」后必须展示，中文状态且优先展示错误
    h.sandbox.setV1TaskFilter('failed');
    const failedHtml = h.elements.get('v1TaskList').innerHTML;
    assert(failedHtml.includes('task-failed-26-full-identifier-999999'), 'failed task beyond index 20 must be shown after filtering');
    assert(failedHtml.includes('>失败<'), 'status must be Chinese label 失败');
    assert(failedHtml.includes('上游网关返回 429 限流错误'), 'failed task must prioritize error text');

    // 进行中筛选：中文状态 排队中 / 处理中
    h.sandbox.setV1TaskFilter('active');
    const activeHtml = h.elements.get('v1TaskList').innerHTML;
    assert(activeHtml.includes('>处理中<') && activeHtml.includes('>排队中<'), 'active statuses must be Chinese');

    // 已完成/取消筛选：中文状态 已完成 / 已取消
    h.sandbox.setV1TaskFilter('done');
    const doneHtml = h.elements.get('v1TaskList').innerHTML;
    assert(doneHtml.includes('>已完成<') && doneHtml.includes('>已取消<'), 'done statuses must be Chinese');

    // 复制完整任务 ID
    await h.sandbox.copyV1TaskId('task-failed-26-full-identifier-999999');
    assert(
      h.clipboardWrites[h.clipboardWrites.length - 1] === 'task-failed-26-full-identifier-999999',
      'copyV1TaskId must copy full task id'
    );

    h.sandbox.closeV1Gateway();
  });

  // 3. 防重复取消 + 仅可见自动刷新 + 防并发 + 防旧结果覆盖 + 失败可重试
  await test('monitor_cancel_dedup_polling_concurrency_stale_and_retry', async () => {
    const h = createHarness();
    let statsCallCount = 0;
    let cancelCallCount = 0;
    let resolveSlowStats = null;
    let resolveCancel = null;
    let mode = 'normal';

    h.setFetch(async (url) => {
      if (url === '/api/v1-gateway/tasks/cancel') {
        cancelCallCount += 1;
        await new Promise((r) => { resolveCancel = r; });
        return {
          ok: true,
          status: 200,
          json: async () => ({
            ok: true,
            message: '任务已标记取消',
            tasks: [{ id: 'task-run-full-001', kind: 'video', status: 'cancelled', service: 'flow2api', model: 'veo', error: '用户已取消' }],
          }),
        };
      }
      if (url === '/api/v1-gateway/stats') {
        statsCallCount += 1;
        const callId = statsCallCount;
        if (mode === 'error') {
          return { ok: false, status: 503, json: async () => ({ ok: false, message: 'unavailable' }) };
        }
        if (mode === 'slow_then_fast' && callId === 2) {
          await new Promise((r) => { resolveSlowStats = r; });
          return {
            ok: true,
            status: 200,
            json: async () => ({ ok: true, stats: { total: 11, success_rate: 50, avg_latency_ms: 900, active_tasks: 1, recent: [] } }),
          };
        }
        const total = mode === 'slow_then_fast' ? 99 : 5;
        return {
          ok: true,
          status: 200,
          json: async () => ({ ok: true, stats: { total, success_rate: 80, avg_latency_ms: 120, active_tasks: 1, recent: [] } }),
        };
      }
      if (url.startsWith('/api/v1-gateway/tasks')) {
        if (mode === 'error') {
          return { ok: false, status: 503, json: async () => ({ ok: false }) };
        }
        return {
          ok: true,
          status: 200,
          json: async () => ({
            ok: true,
            tasks: [{ id: 'task-run-full-001', kind: 'video', status: 'processing', service: 'flow2api', model: 'veo', prompt_preview: 'ocean' }],
          }),
        };
      }
      return { ok: true, status: 200, json: async () => ({ ok: true }) };
    });

    // 非监控页不启动自动刷新
    h.elements.get('v1Overlay').classList.add('show');
    assert(h.intervals.size === 0, 'polling must not run on connect tab');

    // 切到监控页 -> 启动轮询并完成第 1 次加载
    h.sandbox.switchV1Tab('monitor');
    await new Promise((r) => setTimeout(r, 15));
    assert(statsCallCount === 1, 'initial monitor load');
    assert(h.intervals.size === 1, 'polling interval started on monitor tab');

    // 模拟请求 2（慢）在途期间触发自动刷新（应被并发门拦截）-> 再手动触发请求 3（快）-> 最后释放慢请求 2（不得覆盖 99）
    mode = 'slow_then_fast';
    const pSlow = h.sandbox.refreshV1Monitor({ source: 'auto' });
    assert(statsCallCount === 2, 'auto refresh starts request 2');
    h.fireIntervals();
    assert(statsCallCount === 2, 'auto refresh must skip while in-flight (no concurrency)');

    // 手动触发请求 3（快），应抢先更新 total = 99
    await h.sandbox.refreshV1Monitor({ manual: true });
    assert(statsCallCount === 3, 'manual refresh starts request 3');
    assert(h.elements.get('v1StatTotal').textContent === '99', 'newer request should render 99');

    // 释放更早的慢请求 2，验证其结果 (11) 被丢弃不覆盖新结果 (99)
    resolveSlowStats();
    await pSlow;
    assert(h.elements.get('v1StatTotal').textContent === '99', 'stale response must NOT overwrite newer data');

    // 页面隐藏时自动刷新跳过
    h.sandbox.document.visibilityState = 'hidden';
    h.fireIntervals();
    assert(statsCallCount === 3, 'hidden document must skip auto refresh');
    h.sandbox.document.visibilityState = 'visible';

    // 防重复取消：连续调用两次仅发 1 次请求，且按钮显示取消中并禁用
    mode = 'normal';
    const pCancel1 = h.sandbox.cancelV1Task('task-run-full-001');
    const pCancel2 = h.sandbox.cancelV1Task('task-run-full-001');
    assert(cancelCallCount === 1, 'duplicate cancel click must be ignored while in-flight');
    assert(h.elements.get('v1TaskList').innerHTML.includes('取消中…'), 'cancel button should indicate cancelling');
    assert(h.elements.get('v1TaskList').innerHTML.includes('disabled'), 'cancel button should be disabled');
    resolveCancel();
    await Promise.all([pCancel1, pCancel2]);

    // 失败可见可重试
    mode = 'error';
    await h.sandbox.refreshV1Monitor({ manual: true });
    assert(h.elements.get('v1MonitorError').hidden === false, 'monitor error banner must show on failure');
    mode = 'normal';
    await h.sandbox.refreshV1Monitor({ manual: true });
    assert(h.elements.get('v1MonitorError').hidden === true, 'monitor error banner must hide after retry succeeds');

    // 切离监控页后立即停止轮询
    const countBeforeLeave = statsCallCount;
    h.sandbox.switchV1Tab('connect');
    assert(h.intervals.size === 0, 'polling must stop after leaving monitor tab');
    h.fireIntervals();
    assert(statsCallCount === countBeforeLeave, 'no further monitor requests after leaving tab');
  });

  console.log(JSON.stringify({ ok: true, passed: results }));
}

runTests().catch((err) => {
  console.error(err && err.stack ? err.stack : String(err));
  process.exit(1);
});
"""


class V1UiBehaviorUnitTests(unittest.TestCase):
    def test_app_js_v1_connect_and_monitor_behaviors(self):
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
            msg=f"Node 行为单测失败:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )
        payload = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertTrue(payload.get("ok"))
        self.assertEqual(
            set(payload.get("passed", [])),
            {
                "connect_mask_reveal_copy_and_failure_isolation",
                "monitor_zero_rate_filter_50_cn_status_error_priority_and_copy_id",
                "monitor_cancel_dedup_polling_concurrency_stale_and_retry",
            },
        )

    def test_static_asset_versions_and_theme_focus_contracts(self):
        html = (UI_DIR / "index.html").read_text(encoding="utf-8")
        css = (UI_DIR / "style.css").read_text(encoding="utf-8")

        css_ver = re.search(r'/style\.css\?v=([^"\']+)', html)
        js_ver = re.search(r'/app\.js\?v=([^"\']+)', html)
        self.assertIsNotNone(css_ver, "index.html 缺少 style.css 版本查询参数")
        self.assertIsNotNone(js_ver, "index.html 缺少 app.js 版本查询参数")
        self.assertEqual(css_ver.group(1), js_ver.group(1), "CSS 与 JS 静态资源版本应同步更新")
        self.assertNotEqual(css_ver.group(1), "20261223theme", "静态资源版本号应已更新")

        # 关键语义与无障碍结构
        for token in (
            'id="btnToggleV1Key"',
            'id="v1ConnectError"',
            'id="v1MonitorError"',
            'id="v1TaskFilterBar"',
            'data-filter="all"',
            'data-filter="active"',
            'data-filter="failed"',
            'data-filter="done"',
            'id="v1StatRate">—</b>',
        ):
            self.assertIn(token, html, f"index.html 缺少关键标记: {token}")

        # 深浅主题语义变量、键盘焦点和 1100x660 紧凑适配
        for css_token in (
            "--focus-ring:",
            "--v1-badge-err-bg:",
            "--v1-alert-bg:",
            ".v1-tab:focus-visible",
            ".v1-filter-btn:focus-visible",
            ".v1-task-id-btn:focus-visible",
            "@media (max-height: 720px)",
        ):
            self.assertIn(css_token, css, f"style.css 缺少关键规则: {css_token}")


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""第三批前两项（新手接入、账号与算力）行为单元测试。

覆盖两层（零真实网络、零真实账号/算力改动）：
1. 后端 core/account_sync.py：按网关同步结果账本、失败保留上次成功时间、冷却下次可重试时间、
   局部失败仅重试失败项（自动提取 failed_targets 或显式 targets 子集）。
2. 前端 ui/access.js（Node.js VM 沙箱执行真实源码）：新手引导步骤状态与跳过代理/Muse 持久化、
   只读三项验证（管理端在线 / 鉴权成功 / 目录可读，零生成请求且零密钥泄露）、
   账号托管按网关渲染与局部失败重试去重、Colab 三态区分与释放前确认拦截。
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from core import account_sync

BASE_DIR = Path(__file__).resolve().parents[2]
UI_DIR = BASE_DIR / "ui"


class AccountSyncPerGatewayAndRetryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="gm_access_sync_")
        self.mgr_dir = os.path.join(self.tmp.name, "GatewayManager")
        self.ws_dir = self.tmp.name
        os.makedirs(self.mgr_dir, exist_ok=True)
        self.mgr = account_sync.AccountSyncManager(
            manager_dir=self.mgr_dir,
            workspace_dir=self.ws_dir,
            default_proxy_url="http://127.0.0.1:7897",
            admin_token_getter=lambda sid: "dummy-local-token",
        )
        self.email = "demo-user@example.com"
        self.mgr.upsert_account({
            "email": self.email,
            "sync_aistudio2api": True,
            "sync_gemini2api": True,
            "sync_flow2api": True,
            "sync_flowmusic2api": True,
            "sync_vids2api": True,
            "auto_heal": True,
        })
        acc = self.mgr._find(self.email)
        assert acc is not None
        pdir = os.path.join(self.mgr.profiles_root, acc["profile_dir"])
        os.makedirs(pdir, exist_ok=True)
        with open(os.path.join(pdir, "Local State"), "w", encoding="utf-8") as f:
            f.write("{}")
        self.fake_cookies = [
            {"name": "SID", "value": "demo-sid", "domain": ".google.com", "path": "/"},
            {"name": "sb-sb-auth-token.0", "value": "demo-sb", "domain": "www.flowmusic.app", "path": "/"},
        ]

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _get_acc_state(self) -> dict:
        with patch.object(self.mgr, "_fetch_real_tiers", return_value={self.email: "Pro"}):
            st = self.mgr.list_state()
        return next(a for a in st["accounts"] if a["email"] == self.email)

    def test_per_gateway_ledger_and_preserve_last_success_on_partial_failure(self) -> None:
        with (
            patch.object(account_sync, "find_system_chrome", return_value="chrome.exe"),
            patch.object(self.mgr, "_is_headed_alive", return_value=(True, 9222)),
            patch.object(account_sync, "_cdp_collect_cookies", return_value=self.fake_cookies),
            patch.object(account_sync, "_cdp_find_vids_editor_url", return_value="https://docs.google.com/videos/d/demo/edit"),
            patch.object(self.mgr, "_push_to_aistudio2api", return_value=(True, "AIStudio2API: 成功")),
            patch.object(self.mgr, "_push_to_gemini2api", return_value=(True, "Gemini2API: 成功")),
            patch.object(self.mgr, "_push_to_flow2api", return_value=(True, "Flow2API: 成功")),
            patch.object(self.mgr, "_push_to_flowmusic2api", return_value=(True, "FlowMusic2API: 成功")),
            patch.object(self.mgr, "_push_to_vids2api", return_value=(True, "Vids2API: 成功")),
        ):
            ok, _ = self.mgr.sync_account(self.email, is_auto_heal=False)
            self.assertTrue(ok)

        first = self._get_acc_state()
        self.assertEqual(first["failed_targets"], [])
        first_fm_ok_ts = first["gateways"]["flowmusic2api"]["last_success_at"]
        first_vids_ok_ts = first["gateways"]["vids2api"]["last_success_at"]
        self.assertGreater(first_fm_ok_ts, 0)
        self.assertGreater(first_vids_ok_ts, 0)

        # 第二次同步发生局部失败：flowmusic2api 与 vids2api 失败
        with (
            patch.object(account_sync, "find_system_chrome", return_value="chrome.exe"),
            patch.object(self.mgr, "_is_headed_alive", return_value=(True, 9222)),
            patch.object(account_sync, "_cdp_collect_cookies", return_value=self.fake_cookies),
            patch.object(account_sync, "_cdp_find_vids_editor_url", return_value="https://docs.google.com/videos/d/demo/edit"),
            patch.object(self.mgr, "_push_to_aistudio2api", return_value=(True, "AIStudio2API: 成功")),
            patch.object(self.mgr, "_push_to_gemini2api", return_value=(True, "Gemini2API: 成功")),
            patch.object(self.mgr, "_push_to_flow2api", return_value=(True, "Flow2API: 成功")),
            patch.object(self.mgr, "_push_to_flowmusic2api", return_value=(False, "FlowMusic2API: 401 令牌过期")),
            patch.object(self.mgr, "_push_to_vids2api", return_value=(False, "Vids2API: 连接超时")),
        ):
            ok2, _ = self.mgr.sync_account(self.email, is_auto_heal=False)
            self.assertFalse(ok2)

        second = self._get_acc_state()
        self.assertEqual(second["failed_targets"], ["flowmusic2api", "vids2api"])
        self.assertEqual(second["gateways"]["flow2api"]["sync_status"], "ok")
        self.assertEqual(second["gateways"]["flowmusic2api"]["sync_status"], "err")
        self.assertIn("401", second["gateways"]["flowmusic2api"]["sync_message"])
        # 失败时必须保留上一次成功时间
        self.assertEqual(second["gateways"]["flowmusic2api"]["last_success_at"], first_fm_ok_ts)
        self.assertEqual(second["gateways"]["vids2api"]["last_success_at"], first_vids_ok_ts)
        # 人工同步失败不设置冷却，可立即重试
        self.assertEqual(second["gateways"]["flowmusic2api"]["next_retry_at"], 0)
        self.assertEqual(second["gateways"]["flowmusic2api"]["retry_left_sec"], 0)

    def test_retry_failed_targets_only_touches_failed_gateways(self) -> None:
        # 先构造局部失败：仅 flowmusic2api 与 vids2api 失败
        with (
            patch.object(account_sync, "find_system_chrome", return_value="chrome.exe"),
            patch.object(self.mgr, "_is_headed_alive", return_value=(True, 9222)),
            patch.object(account_sync, "_cdp_collect_cookies", return_value=self.fake_cookies),
            patch.object(account_sync, "_cdp_find_vids_editor_url", return_value="https://docs.google.com/videos/d/demo/edit"),
            patch.object(self.mgr, "_push_to_aistudio2api", return_value=(True, "ai ok")),
            patch.object(self.mgr, "_push_to_gemini2api", return_value=(True, "gm ok")),
            patch.object(self.mgr, "_push_to_flow2api", return_value=(True, "f2 ok")),
            patch.object(self.mgr, "_push_to_flowmusic2api", return_value=(False, "fm fail")),
            patch.object(self.mgr, "_push_to_vids2api", return_value=(False, "vids fail")),
        ):
            self.mgr.sync_account(self.email, is_auto_heal=False)

        touched: list[str] = []
        with (
            patch.object(account_sync, "find_system_chrome", return_value="chrome.exe"),
            patch.object(self.mgr, "_is_headed_alive", return_value=(True, 9222)),
            patch.object(account_sync, "_cdp_collect_cookies", return_value=self.fake_cookies),
            patch.object(account_sync, "_cdp_find_vids_editor_url", return_value="https://docs.google.com/videos/d/demo/edit"),
            patch.object(self.mgr, "_push_to_aistudio2api", side_effect=lambda *a, **k: (touched.append("aistudio2api") or (True, "ok"))),
            patch.object(self.mgr, "_push_to_gemini2api", side_effect=lambda *a, **k: (touched.append("gemini2api") or (True, "ok"))),
            patch.object(self.mgr, "_push_to_flow2api", side_effect=lambda *a, **k: (touched.append("flow2api") or (True, "ok"))),
            patch.object(self.mgr, "_push_to_flowmusic2api", side_effect=lambda *a, **k: (touched.append("flowmusic2api") or (True, "fm fixed"))),
            patch.object(self.mgr, "_push_to_vids2api", side_effect=lambda *a, **k: (touched.append("vids2api") or (True, "vids fixed"))),
        ):
            ok, msg = self.mgr.retry_failed_targets(self.email)
            self.assertTrue(ok)
            self.assertIn("fm fixed", msg)
            self.assertEqual(touched, ["flowmusic2api", "vids2api"])

            # 全部恢复后再次调用 retry_failed_targets 应直接提示无失败项且不触碰任何网关
            touched.clear()
            ok_empty, msg_empty = self.mgr.retry_failed_targets(self.email)
            self.assertFalse(ok_empty)
            self.assertIn("没有待重试", msg_empty)
            self.assertEqual(touched, [])

        after = self._get_acc_state()
        self.assertEqual(after["failed_targets"], [])
        self.assertEqual(after["gateways"]["flowmusic2api"]["sync_status"], "ok")
        self.assertEqual(after["gateways"]["vids2api"]["sync_status"], "ok")

    def test_auto_heal_partial_failure_records_cooldown_and_manual_retry_clears_it(self) -> None:
        now0 = int(time.time())
        with (
            patch.object(account_sync, "find_system_chrome", return_value="chrome.exe"),
            patch.object(self.mgr, "_is_headed_alive", return_value=(True, 9222)),
            patch.object(account_sync, "_cdp_collect_cookies", return_value=self.fake_cookies),
            patch.object(self.mgr, "_push_to_flow2api", return_value=(True, "Flow2API: 成功")),
            patch.object(self.mgr, "_push_to_flowmusic2api", return_value=(False, "FlowMusic2API: 失败")),
        ):
            ok, _ = self.mgr.sync_account(self.email, is_auto_heal=True, only_targets={"flow2api", "flowmusic2api"})
            self.assertFalse(ok)

        st = self._get_acc_state()
        self.assertEqual(st["gateways"]["flow2api"]["sync_status"], "ok")
        self.assertEqual(st["gateways"]["flow2api"]["heal_failures"], 0)
        self.assertEqual(st["gateways"]["flowmusic2api"]["sync_status"], "err")
        self.assertEqual(st["gateways"]["flowmusic2api"]["heal_failures"], 1)
        self.assertGreater(st["gateways"]["flowmusic2api"]["next_retry_at"], now0 + 3000)
        self.assertGreater(st["gateways"]["flowmusic2api"]["retry_left_sec"], 3000)
        self.assertEqual(st["failed_targets"], ["flowmusic2api"])

        # 人工局部重试 flowmusic2api 成功后，清零失败计数与冷却
        with (
            patch.object(account_sync, "find_system_chrome", return_value="chrome.exe"),
            patch.object(self.mgr, "_is_headed_alive", return_value=(True, 9222)),
            patch.object(account_sync, "_cdp_collect_cookies", return_value=self.fake_cookies),
            patch.object(self.mgr, "_push_to_flowmusic2api", return_value=(True, "FlowMusic2API: 手动修复")),
        ):
            ok_fix, _ = self.mgr.retry_failed_targets(self.email, targets=["flowmusic2api", "flow2api", "unknown_gw"])
            self.assertTrue(ok_fix)

        st2 = self._get_acc_state()
        self.assertEqual(st2["gateways"]["flowmusic2api"]["sync_status"], "ok")
        self.assertEqual(st2["gateways"]["flowmusic2api"]["heal_failures"], 0)
        self.assertEqual(st2["gateways"]["flowmusic2api"]["next_retry_at"], 0)
        self.assertEqual(st2["failed_targets"], [])

    def test_disabled_gateway_excluded_from_failed_targets(self) -> None:
        self.mgr._record_result(
            self.email,
            "warn",
            "partial",
            targets=["flowmusic2api", "vids2api"],
            target_outcomes={
                "flowmusic2api": {"ok": False, "outcome": "failed", "message": "fm err"},
                "vids2api": {"ok": False, "outcome": "failed", "message": "vids err"},
            },
        )
        self.assertEqual(self.mgr.get_failed_targets(self.email), ["flowmusic2api", "vids2api"])
        self.mgr.upsert_account({"email": self.email, "sync_vids2api": False})
        self.assertEqual(self.mgr.get_failed_targets(self.email), ["flowmusic2api"])


NODE_ACCESS_HARNESS = r"""
const fs = require('fs');
const vm = require('vm');
const path = require('path');

const accessJsPath = process.argv[1];
const code = fs.readFileSync(accessJsPath, 'utf8');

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
  constructor(tag = 'div', id = '', doc = null) {
    this.tagName = String(tag).toUpperCase();
    this.id = id;
    this._doc = doc;
    this.classList = new FakeClassList();
    this.attributes = {};
    this.children = [];
    this.parentNode = null;
    this._innerHTML = '';
    this.textContent = '';
    this.style = {};
    this.disabled = false;
    this.value = '';
    this.checked = false;
    this.hidden = false;
    this.href = '';
    this.listeners = {};
  }
  removeAttribute(k) { delete this.attributes[k]; if (k === 'href') this.href = ''; }
  set innerHTML(val) {
    this._innerHTML = String(val ?? '');
  }
  get innerHTML() { return this._innerHTML; }
  setAttribute(k, v) { this.attributes[k] = String(v); if (k === 'href') this.href = String(v); }
  getAttribute(k) { return this.attributes[k] ?? null; }
  appendChild(child) {
    child.parentNode = this;
    this.children.push(child);
    if (this._doc && child.id) this._doc._register(child);
    return child;
  }
  insertBefore(child, ref) {
    child.parentNode = this;
    const idx = this.children.indexOf(ref);
    if (idx >= 0) this.children.splice(idx, 0, child);
    else this.children.push(child);
    if (this._doc && child.id) this._doc._register(child);
    return child;
  }
  querySelector(sel) {
    if (sel === '[data-pg-onboarding-root="1"]') {
      return this.children.find((c) => c.getAttribute('data-pg-onboarding-root') === '1') || null;
    }
    return null;
  }
  querySelectorAll() { return []; }
  addEventListener(ev, fn) {
    this.listeners[ev] = this.listeners[ev] || [];
    this.listeners[ev].push(fn);
  }
  focus() {
    if (this._doc) this._doc.activeElement = this;
  }
}

function createHarness(initialStorage = {}) {
  const elements = new Map();
  const doc = {
    readyState: 'complete',
    activeElement: null,
    _register(el) { if (el.id) elements.set(el.id, el); },
    getElementById(id) {
      if (elements.has(id)) return elements.get(id);
      // 懒查确认框内部 id（由 innerHTML 渲染的占位元素在测试中按需注册）
      return null;
    },
    createElement(tag) { return new FakeElement(tag, '', doc); },
    addEventListener() {},
  };

  const reg = (id, tag = 'div') => {
    const el = new FakeElement(tag, id, doc);
    elements.set(id, el);
    return el;
  };

  doc.body = reg('body', 'body');
  reg('toast');
  reg('onboardingBanner');
  const v1Connect = reg('v1PanelConnect');
  v1Connect.appendChild(reg('v1Examples'));
  reg('accountSyncModal');
  reg('accountSyncList');
  reg('btnSyncAllAccounts', 'button');
  reg('accountHostTabs');
  reg('accountTabGoogle', 'button');
  reg('accountTabGrok', 'button');
  reg('googleAccountPanel');
  const grokPanel = reg('grokAccountPanel');
  grokPanel.hidden = true;
  reg('grokLoginBox');
  const grokLoading = reg('grokLoadingBox');
  grokLoading.hidden = true;
  reg('grokLoginHint');
  const grokLoginFail = reg('grokLoginFail');
  grokLoginFail.hidden = true;
  reg('grokLoginFailText');
  const grokAuthed = reg('grokAuthedBox');
  grokAuthed.hidden = true;
  reg('grokAdminPassword', 'input');
  reg('btnGrokLogin', 'button');
  reg('btnGrokLogout', 'button');
  reg('btnGrokReload', 'button');
  reg('grokChannelLabel');
  reg('btnGrokEnableBuild', 'button');
  reg('btnGrokWebLogin', 'button');
  const grokWebLoginBox = reg('grokWebLoginBox');
  grokWebLoginBox.hidden = true;
  reg('grokWebLoginStatus');
  reg('btnGrokDeviceStart', 'button');
  const grokDeviceBox = reg('grokDeviceBox');
  grokDeviceBox.hidden = true;
  reg('grokDeviceCode');
  reg('grokDeviceLink', 'a');
  reg('grokDeviceStatus');
  reg('btnGrokDeviceCancel', 'button');
  const grokProvider = reg('grokImportProvider', 'select');
  grokProvider.value = 'web';
  reg('grokSsoInput', 'textarea');
  reg('btnGrokImport', 'button');
  reg('grokAccountList');
  const colabModal = reg('colabModal');
  const colabWrap = reg('colabMetricsWrap');
  colabWrap.appendChild(reg('colabCompactMetrics'));
  colabModal.appendChild(colabWrap);
  reg('colabAccountSelect', 'select');
  reg('tbody');

  // 确认框子元素便于断言（在创建 overlay 后挂载）
  const origAppend = doc.body.appendChild.bind(doc.body);
  doc.body.appendChild = (child) => {
    origAppend(child);
    if (child.id === 'pgColabReleaseOverlay') {
      reg('pgColabReleaseSummary');
      reg('pgBtnCancelColabRelease', 'button');
      reg('pgBtnConfirmColabRelease', 'button');
    }
    return child;
  };

  const toasts = [];
  const fetchCalls = [];
  let fetchHandler = async () => ({ ok: true, status: 200, json: async () => ({ ok: true }) });
  const storage = Object.assign({}, initialStorage);
  const testModalOpens = [];
  const runModelTests = [];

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
    URL,
    encodeURIComponent,
    setTimeout,
    clearTimeout,
    document: doc,
    localStorage: {
      getItem(k) { return Object.prototype.hasOwnProperty.call(storage, k) ? storage[k] : null; },
      setItem(k, v) { storage[k] = String(v); },
    },
    toast(msg, ok) { toasts.push({ msg, ok }); },
    applyState() {},
    renderAccountSyncState() {},
    renderColabModal() {},
    openAccountSyncModal() {},
    closeModal() {},
    stopAllColabSessions() { throw new Error('original stopAllColabSessions must be intercepted by confirm'); },
    pollStatus() {},
    openTestModal(id, name) { testModalOpens.push({ id, name }); },
    runModelTest() { runModelTests.push(true); },
    fetch(url, opts) {
      fetchCalls.push({ url, method: (opts && opts.method) || 'GET', opts: opts || {} });
      return fetchHandler(url, opts || {});
    },
  };
  sandbox.window = sandbox;

  vm.runInNewContext(code, sandbox, { filename: path.basename(accessJsPath) });

  return {
    sandbox,
    api: sandbox.PrismGateAccess,
    elements,
    toasts,
    fetchCalls,
    storage,
    testModalOpens,
    runModelTests,
    setFetch(fn) { fetchHandler = fn; },
  };
}

function assert(cond, msg) {
  if (!cond) throw new Error('ASSERTION FAILED: ' + msg);
}

async function run() {
  const passed = [];
  async function test(name, fn) {
    await fn();
    passed.push(name);
  }

  // 1. 新手接入步骤状态 + 跳过代理/Muse 持久化
  await test('onboarding_status_and_skip_persistence', async () => {
    const h = createHarness();
    const baseStatus = {
      proxy_url: '',
      services: [
        { id: 'aistudio2api', name: 'AIStudio2API', running: true, account: { state: 'warn' } },
        { id: 'muse2api', name: 'Muse2API', running: true, account: { state: 'warn' } },
      ],
    };
    h.api.onStatusUpdate(baseStatus);
    let stepRes = h.api.computeOnboardingSteps(baseStatus, null, h.api.getState().skips, null);
    assert(stepRes.steps[0].status === 'optional', 'proxy should start optional');
    assert(stepRes.steps[1].status === 'todo', 'google should start todo');
    assert(stepRes.steps[2].status === 'optional', 'muse should start optional');
    assert(stepRes.steps[3].status === 'todo', 'verify should start todo');

    // 跳过代理与 Muse
    h.api.toggleOnboardingSkip('proxy');
    h.api.toggleOnboardingSkip('muse');
    assert(h.api.getState().skips.proxy === true && h.api.getState().skips.muse === true, 'skips saved');
    assert(h.storage.prismgate_onboarding_skips_v1.includes('"proxy":true'), 'persisted to localStorage');

    // 模拟刷新页面恢复 localStorage
    const h2 = createHarness(h.storage);
    assert(h2.api.getState().skips.proxy === true && h2.api.getState().skips.muse === true, 'skips restored after reload');

    // Google 和 Muse 就绪后标记已完成
    const readyStatus = {
      proxy_url: 'http://127.0.0.1:7897',
      services: [
        { id: 'aistudio2api', name: 'AIStudio2API', running: true, account: { state: 'ok' } },
        { id: 'muse2api', name: 'Muse2API', running: true, account: { state: 'ok' } },
      ],
    };
    const rReady = h2.api.computeOnboardingSteps(readyStatus, null, { proxy: false, muse: true }, null);
    assert(rReady.steps[0].status === 'done', 'configured proxy becomes done');
    assert(rReady.steps[1].status === 'done', 'google ready becomes done');
    assert(rReady.steps[2].status === 'done', 'muse ready overrides skip to done');
  });

  // 2. 只读三项验证：管理端在线 / 鉴权成功 / 目录可读 + 零生成请求 + 零密钥泄露
  await test('readonly_verify_three_items_and_zero_key_leak', async () => {
    const h = createHarness();
    const FAKE_KEY = 'fake-unit-secret-token-998877';
    let mode = 'ok';

    h.setFetch(async (url, opts) => {
      if (url === '/api/status') {
        if (mode === 'offline') return { ok: false, status: 503, json: async () => ({}) };
        return {
          ok: true,
          status: 200,
          json: async () => ({ running_count: 5, total_count: 6, services: [{ id: 'aistudio2api', name: 'AIStudio', running: true, account: { state: 'ok' } }] }),
        };
      }
      if (url === '/api/v1-gateway') {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            ok: true,
            gateway: { openai_base_url: 'http://127.0.0.1:18999/v1', api_key: FAKE_KEY, auth_required: true },
          }),
        };
      }
      if (url === '/v1/models') {
        if (mode === 'auth_fail') return { ok: false, status: 401, json: async () => ({ error: 'unauthorized' }) };
        if (mode === 'empty') return { ok: true, status: 200, json: async () => ({ data: [] }) };
        assert(opts.headers && opts.headers.Authorization === 'Bearer ' + FAKE_KEY, 'must send Bearer header');
        return {
          ok: true,
          status: 200,
          json: async () => ({
            data: [{ id: 'auto/chat-best' }, { id: 'gemini-2.5-pro' }, { id: 'imagen-4' }],
          }),
        };
      }
      throw new Error('Unexpected fetch url: ' + url);
    });

    const resOk = await h.api.runReadonlyVerify('v1-connect');
    assert(resOk.manager_online.status === 'pass', 'manager online pass');
    assert(resOk.auth_ok.status === 'pass', 'auth ok pass');
    assert(resOk.catalog_readable.status === 'pass', 'catalog readable pass');
    assert(resOk.catalog_readable.detail.includes('2 个模型') && resOk.catalog_readable.detail.includes('1 个自动路由'), 'separates models and routes');
    assert(h.fetchCalls.every((c) => c.method === 'GET'), 'must ONLY issue GET requests');
    assert(h.runModelTests.length === 0, 'must NEVER auto-run generation test');

    const hostHtml = h.elements.get('pgV1ReadonlyVerifyHost').innerHTML;
    assert(!hostHtml.includes(FAKE_KEY), 'fake key must NEVER appear in DOM');
    assert(!JSON.stringify(resOk).includes(FAKE_KEY), 'fake key must NEVER appear in verify state');

    // 401 鉴权失败场景
    mode = 'auth_fail';
    const res401 = await h.api.runReadonlyVerify('v1-connect');
    assert(res401.manager_online.status === 'pass', 'manager still online');
    assert(res401.auth_ok.status === 'fail' && res401.auth_ok.label === '鉴权失败', 'auth_ok fails on 401');
    assert(res401.catalog_readable.status === 'fail', 'catalog blocked on 401');

    // 空目录场景
    mode = 'empty';
    const resEmpty = await h.api.runReadonlyVerify('v1-connect');
    assert(resEmpty.auth_ok.status === 'pass', 'auth ok on empty catalog');
    assert(resEmpty.catalog_readable.status === 'warn', 'empty catalog warns');
  });

  // 3. 账号托管按网关渲染与局部失败仅重试失败项（含并发去重）
  await test('account_sync_per_gateway_render_and_retry_failed_only', async () => {
    const h = createHarness();
    let resolveRetry = null;
    const retryBodies = [];

    h.setFetch(async (url, opts) => {
      if (url === '/api/account-sync/sync') {
        retryBodies.push(JSON.parse(opts.body));
        await new Promise((r) => { resolveRetry = r; });
        return {
          ok: true,
          status: 200,
          json: async () => ({ ok: true, message: '已重试失败项', state: null }),
        };
      }
      return { ok: true, status: 200, json: async () => ({ ok: true }) };
    });

    const nowSec = Math.floor(Date.now() / 1000);
    const sampleState = {
      chrome_available: true,
      healing: false,
      accounts: [
        {
          email: 'demo@example.com',
          tier: 'Pro',
          profile_ready: true,
          live_status: 'warn',
          last_sync_at: nowSec - 60,
          last_success_at: nowSec - 60,
          last_message: 'FlowMusic2API 失败',
          failed_targets: ['flowmusic2api', 'vids2api'],
          heal_paused_targets: [],
          gateways: {
            aistudio2api: { enabled: true, state: 'ok', label: '剩390天', sync_status: 'ok', sync_outcome: 'skipped_healthy', sync_message: '健康跳过', last_success_at: nowSec - 60, next_retry_at: 0, retry_left_sec: 0 },
            gemini2api: { enabled: true, state: 'ok', label: '剩390天', sync_status: 'ok', sync_outcome: 'synced', sync_message: '已同步', last_success_at: nowSec - 60, next_retry_at: 0, retry_left_sec: 0 },
            flow2api: { enabled: true, state: 'ok', label: '正常', sync_status: 'ok', sync_outcome: 'synced', sync_message: '已同步', last_success_at: nowSec - 60, next_retry_at: 0, retry_left_sec: 0 },
            flowmusic2api: { enabled: true, state: 'err', label: '过期', sync_status: 'err', sync_outcome: 'failed', sync_message: '401 凭证失效', last_success_at: nowSec - 7200, next_retry_at: nowSec + 1800, retry_left_sec: 1800 },
            vids2api: { enabled: true, state: 'err', label: '离线', sync_status: 'err', sync_outcome: 'failed', sync_message: '连接超时', last_success_at: 0, next_retry_at: 0, retry_left_sec: 0 },
          },
        },
      ],
    };

    h.api.renderAccountSync(sampleState);
    const html = h.elements.get('accountSyncList').innerHTML;
    assert(html.includes('仅重试失败项 (2)'), 'must render partial retry button with count');
    assert(html.includes('401 凭证失效'), 'must render per-gateway error message');
    assert(html.includes('从未成功'), 'must show never succeeded when last_success_at=0');
    assert(html.includes('可立即重试'), 'must show immediate retry when no cooldown');
    assert(html.includes('剩 30m'), 'must show cooldown countdown for flowmusic2api');

    // 连续触发两次局部重试只发 1 次请求，且只含失败项
    const p1 = h.api.retryFailedAccountSync('demo@example.com', ['flowmusic2api', 'vids2api']);
    const p2 = h.api.retryFailedAccountSync('demo@example.com', ['flowmusic2api', 'vids2api']);
    assert(retryBodies.length === 1, 'duplicate retry must be deduplicated');
    assert(retryBodies[0].only_failed === true, 'must pass only_failed=true');
    assert(JSON.stringify(retryBodies[0].targets) === JSON.stringify(['flowmusic2api', 'vids2api']), 'must only send failed targets');
    resolveRetry();
    await Promise.all([p1, p2]);
  });

  // 4. Colab 三态区分与释放前确认拦截
  await test('colab_tri_state_and_release_confirmation_guard', async () => {
    const h = createHarness();
    let stopCalls = 0;
    h.setFetch(async (url, opts) => {
      if (url === '/api/colab/stop-all') {
        stopCalls += 1;
        return {
          ok: true,
          status: 200,
          json: async () => ({
            ok: true,
            message: '已释放',
            colab: { installed: true, authenticated: true, active_email: 'demo@example.com', active_sessions: 0, accounts: [{ email: 'demo@example.com', authenticated: true, active_sessions: 0, compute_units: '99.5 CU' }] },
          }),
        };
      }
      return { ok: true, status: 200, json: async () => ({ ok: true }) };
    });

    const tUnauth = h.api.classifyColabState({ installed: true, authenticated: false, active_email: 'demo@example.com', accounts: [{ email: 'demo@example.com', authenticated: false, active_sessions: 0 }] }, 'demo@example.com');
    assert(tUnauth.authCode === 'unauthenticated' && tUnauth.authLabel === '未授权', 'unauthenticated state');

    const tIdle = h.api.classifyColabState({ installed: true, authenticated: true, active_email: 'demo@example.com', accounts: [{ email: 'demo@example.com', authenticated: true, active_sessions: 0, compute_units: '100 CU' }] }, 'demo@example.com');
    assert(tIdle.authCode === 'authorized' && tIdle.runCode === 'idle' && tIdle.authLabel === '授权正常', 'authorized idle state');

    const runningColab = {
      installed: true,
      authenticated: true,
      active_email: 'demo@example.com',
      active_sessions: 2,
      accounts: [{ email: 'demo@example.com', authenticated: true, active_sessions: 2, compute_units: '98.2 CU', usage_text: 'Usage rate: 1.96/hr' }],
    };
    const tRun = h.api.classifyColabState(runningColab, 'demo@example.com');
    assert(tRun.authCode === 'authorized' && tRun.runCode === 'running' && tRun.activeSessions === 2, 'authorized running state');

    h.api.renderColab(runningColab);
    const triBar = h.elements.get('pgColabTriBar');
    assert(triBar.getAttribute('data-auth-state') === 'authorized', 'tri bar auth attr');
    assert(triBar.getAttribute('data-run-state') === 'running', 'tri bar run attr');

    // 点击释放：必须弹确认框、焦点在取消按钮、尚未发 stop-all
    h.sandbox.stopAllColabSessions();
    assert(h.api.getState().releaseConfirmOpen === true, 'confirm overlay must open');
    assert(stopCalls === 0, 'opening confirm must NOT call stop-all');
    assert(h.elements.get('pgColabReleaseSummary').innerHTML.includes('2 个活跃会话'), 'summary must show session count');
    assert(h.sandbox.document.activeElement === h.elements.get('pgBtnCancelColabRelease'), 'default focus must be on Cancel');

    // 取消：绝不发 stop-all
    h.api.closeColabReleaseConfirm();
    assert(h.api.getState().releaseConfirmOpen === false, 'confirm closed');
    assert(stopCalls === 0, 'cancel must NOT call stop-all');

    // 再次打开并确认：发送 1 次 stop-all
    h.sandbox.stopAllColabSessions();
    await h.api.confirmColabRelease();
    assert(stopCalls === 1, 'confirm sends exactly one stop-all');
    assert(h.api.getState().releaseConfirmOpen === false, 'confirm closes after release');
  });

  // 5. Grok 多账号：登录不回显密码、列表脱敏、设备登录校验外链、默认 Web 导入 SSO
  await test('grok_multi_account_panel_login_device_import_and_secret_hygiene', async () => {
    const h = createHarness();
    const FAKE_PASSWORD = 'fake-grok-admin-pass-7788';
    const FAKE_SSO = 'fake-sso-cookie-value-should-never-render';
    const FAKE_SSO_2 = 'fake-sso-cookie-value-second-line';
    const grokCalls = [];
    let loggedIn = false;
    let pollCount = 0;
    const accounts = [
      { id: 'acc-web-1', label: 'web-user-***', provider: 'web', status: 'ok', enabled: true, quota: '剩 12 次', needs_reauth: false, sso: FAKE_SSO },
      { id: 'acc-build-1', label: '<img src=x onerror=alert(1)>', provider: 'build', status: 'ok', enabled: true, quota: 'Build 额度正常', needs_reauth: false },
      { id: 'acc-console-1', label: 'console-***', provider: 'console', status: 'expired', enabled: false, quota: '0', needs_reauth: true },
    ];

    h.setFetch(async (url, opts) => {
      grokCalls.push({ url, method: (opts && opts.method) || 'GET', body: opts && opts.body ? JSON.parse(opts.body) : {} });
      if (url === '/api/grok-accounts/login') {
        const body = JSON.parse(opts.body);
        if (body.password !== FAKE_PASSWORD) {
          return { ok: true, status: 200, json: async () => ({ ok: false, error: '密码错误 ' + body.password }) };
        }
        loggedIn = true;
        return { ok: true, status: 200, json: async () => ({ ok: true }) };
      }
      if (url === '/api/grok-accounts/logout') {
        loggedIn = false;
        return { ok: true, status: 200, json: async () => ({ ok: true }) };
      }
      if (url === '/api/grok-accounts/list') {
        const body = opts && opts.body ? JSON.parse(opts.body) : {};
        if (!loggedIn && body.auto_login) loggedIn = true;
        if (!loggedIn) return { ok: false, status: 401, json: async () => ({ ok: false, error: 'unauthorized' }) };
        return { ok: true, status: 200, json: async () => ({ ok: true, accounts, channels: ['Web'], build_enabled: false }) };
      }
      if (url === '/api/grok-accounts/enable-build') {
        return { ok: true, status: 200, json: async () => ({ ok: true, channels: ['Web', 'Build'], build_enabled: true }) };
      }
      if (url === '/api/grok-accounts/web-login-start') {
        return { ok: true, status: 200, json: async () => ({ ok: true, session_id: 'web-sess-1', status: 'pending' }) };
      }
      if (url === '/api/grok-accounts/web-login-poll') {
        return { ok: true, status: 200, json: async () => ({ ok: true, status: 'pending' }) };
      }
      if (url === '/api/grok-accounts/web-login-cancel') {
        return { ok: true, status: 200, json: async () => ({ ok: true, status: 'cancelled' }) };
      }
      if (url === '/api/grok-accounts/device-start') {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            ok: true,
            session_id: 'sess-demo-1',
            user_code: 'WDJB-MJHT',
            verification_url: 'https://accounts.x.ai/oauth2/device',
            interval: 5,
          }),
        };
      }
      if (url === '/api/grok-accounts/device-poll') {
        pollCount += 1;
        if (pollCount === 1) return { ok: true, status: 200, json: async () => ({ ok: true, status: 'pending' }) };
        if (pollCount === 2) return { ok: true, status: 200, json: async () => ({ ok: true, status: 'expired' }) };
        return { ok: true, status: 200, json: async () => ({ ok: true, status: 'succeeded' }) };
      }
      if (url === '/api/grok-accounts/import') {
        const body = JSON.parse(opts.body);
        accounts.push({
          id: 'acc-imported-' + accounts.length,
          label: body.provider + '-imported-***',
          provider: body.provider,
          status: 'ok',
          enabled: true,
          quota: '新导入',
          needs_reauth: false,
        });
        return { ok: true, status: 200, json: async () => ({ ok: true }) };
      }
      if (url === '/api/grok-accounts/toggle' || url === '/api/grok-accounts/refresh') {
        return { ok: true, status: 200, json: async () => ({ ok: true }) };
      }
      throw new Error('Unexpected fetch url: ' + url);
    });

    assert(h.api.sanitizeGrokVerificationUrl('javascript:alert(1)') === '', 'javascript url rejected');
    assert(h.api.sanitizeGrokVerificationUrl('http://accounts.x.ai/oauth2/device') === '', 'http url rejected');
    assert(h.api.sanitizeGrokVerificationUrl('https://evil.example/phish') === '', 'foreign host rejected');
    assert(h.api.sanitizeGrokVerificationUrl('https://accounts.x.ai/oauth2/device').indexOf('https://accounts.x.ai/') === 0, 'official https url accepted');

    await h.api.refreshGrokPanel(true);
    assert(h.api.getState().grokLoggedIn === true, 'unified auto login opens grok panel');
    assert(h.elements.get('grokLoginBox').hidden === true, 'password box stays hidden after unified login');
    h.elements.get('grokAdminPassword').value = FAKE_PASSWORD;
    await h.api.loginGrokAdmin();
    assert(h.elements.get('grokAdminPassword').value === '', 'password input cleared after login');
    assert(h.api.getState().grokLoggedIn === true, 'logged in after admin login');
    const listHtml = h.elements.get('grokAccountList').innerHTML;
    assert(listHtml.includes('web-user-***'), 'redacted web label rendered');
    assert(listHtml.includes('&lt;img src=x onerror=alert(1)&gt;'), 'xss label escaped');
    assert(!listHtml.includes(FAKE_SSO), 'backend sso field must never render');
    assert(!listHtml.includes(FAKE_PASSWORD), 'password must never render');
    assert(listHtml.includes('Web'), 'web channel badge shown');
    assert(listHtml.includes('Build'), 'build channel badge shown');
    assert(listHtml.includes('登录'), 'account card has login action');
    assert(listHtml.includes('刷新'), 'account card has refresh action');
    assert(!h.elements.get('grokAccountList').innerHTML.includes('手动导入'), 'sso paste UI removed');

    await h.api.startGrokDeviceLogin();
    assert(h.elements.get('grokDeviceCode').textContent === 'WDJB-MJHT', 'device short code shown');
    assert(h.elements.get('grokDeviceLink').getAttribute('href') === 'https://accounts.x.ai/oauth2/device', 'safe verification url rendered');
    await h.api.pollGrokDevice();
    assert(h.api.getState().grokDevice && h.api.getState().grokDevice.userCode === 'WDJB-MJHT', 'pending keeps device session');
    await h.api.pollGrokDevice();
    assert(h.api.getState().grokDevice === null, 'expired clears device session');

    pollCount = 2;
    await h.api.startGrokDeviceLogin();
    await h.api.pollGrokDevice();
    assert(h.api.getState().grokDevice === null, 'succeeded clears device session');

    await h.api.startGrokWebLogin('acc-web-1');
    assert(grokCalls.some((c) => c.url === '/api/grok-accounts/web-login-start' && c.body.id === 'acc-web-1'), 'web login posts account id');
    h.api.cancelGrokWebLogin({ silent: true });
    const afterImportHtml = h.elements.get('grokAccountList').innerHTML + JSON.stringify(h.toasts);
    assert(!afterImportHtml.includes(FAKE_SSO) && !afterImportHtml.includes(FAKE_SSO_2), 'sso never appears in DOM or toast');

    await h.api.toggleGrokAccount('acc-web-1', false);
    await h.api.refreshGrokAccount('acc-build-1');
    assert(grokCalls.some((c) => c.url === '/api/grok-accounts/toggle' && c.body.id === 'acc-web-1' && c.body.enabled === false), 'toggle posts enabled flag');
    assert(grokCalls.some((c) => c.url === '/api/grok-accounts/refresh' && c.body.id === 'acc-build-1'), 'refresh posts account id');

    h.api.cancelGrokDeviceLogin({ silent: true });
    await h.api.logoutGrokAdmin();
    assert(h.api.getState().grokLoggedIn === false, 'logout clears grok session');
    assert(h.api.getState().grokDevice === null, 'cancel/logout clears device polling');
    assert(h.elements.get('grokAdminPassword').value === '', 'logout keeps password field empty');
  });

  console.log(JSON.stringify({ ok: true, passed }));
}

run().catch((err) => {
  console.error(err && err.stack ? err.stack : String(err));
  process.exit(1);
});
"""


class AccessUiNodeBehaviorTests(unittest.TestCase):
    def test_access_js_behaviors_in_node_vm(self) -> None:
        proc = subprocess.run(
            ["node", "-e", NODE_ACCESS_HARNESS, str(UI_DIR / "access.js")],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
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
                "onboarding_status_and_skip_persistence",
                "readonly_verify_three_items_and_zero_key_leak",
                "account_sync_per_gateway_render_and_retry_failed_only",
                "colab_tri_state_and_release_confirmation_guard",
                "grok_multi_account_panel_login_device_import_and_secret_hygiene",
            },
        )


if __name__ == "__main__":
    unittest.main()

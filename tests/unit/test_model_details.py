# -*- coding: utf-8 -*-
"""选模型（第三批）：model_catalog 元数据、ui/model_details.js 行为单测与 BeefTV 插件参数契约测试。

零网络、零真实生成、零运行态修改；当 CI 环境中不存在兄弟仓 BeefTV 时自动跳过跨仓契约用例。
"""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import colab_studio, model_catalog, model_health, v1_gateway

BASE_DIR = Path(__file__).resolve().parents[2]
UI_DIR = BASE_DIR / "ui"
BEEFTV_PROVIDER_PATH = Path(os.environ.get("BEEFTV_PROVIDER_PATH") or (BASE_DIR.parent / "BeefTV" / "beeftv-plugin-gateway-manager" / "provider.mjs"))


NODE_UNIT_HARNESS = r"""
const fs = require('fs');
const vm = require('vm');
const path = require('path');

const jsPath = process.argv[1];
const code = fs.readFileSync(jsPath, 'utf8');

class FakeElement {
  constructor(tag = 'div', dataset = {}) {
    this.tagName = String(tag).toUpperCase();
    this.dataset = Object.assign({}, dataset);
    this.innerHTML = '';
    this.listeners = {};
    this.parentElement = null;
    this.focused = false;
  }
  addEventListener(ev, fn) {
    this.listeners[ev] = this.listeners[ev] || [];
    this.listeners[ev].push(fn);
  }
  dispatch(ev, eventObj) {
    for (const fn of this.listeners[ev] || []) {
      fn(eventObj);
    }
  }
  querySelectorAll() { return []; }
  focus() { this.focused = true; }
}

function createSandbox() {
  const clipboardWrites = [];
  const toasts = [];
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
    WeakMap,
    WeakSet,
    JSON,
    Promise,
    Error,
    RegExp,
    navigator: {
      clipboard: {
        async writeText(txt) {
          clipboardWrites.push(String(txt));
        },
      },
    },
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  vm.runInNewContext(code, sandbox, { filename: path.basename(jsPath) });
  return { sandbox, clipboardWrites, toasts, api: sandbox.PrismGateModelDetails };
}

function assert(cond, msg) {
  if (!cond) throw new Error('ASSERTION FAILED: ' + msg);
}

async function main() {
  const passed = [];
  async function test(name, fn) {
    await fn();
    passed.push(name);
  }

  await test('independent_scope_no_global_leak', async () => {
    const { sandbox, api } = createSandbox();
    assert(api && typeof api.renderModels === 'function', 'PrismGateModelDetails.renderModels exists');
    assert(typeof api.extractModelDetails === 'function', 'extractModelDetails exists');
    assert(typeof api.buildModelExample === 'function', 'buildModelExample exists');
    assert(typeof sandbox.escapeHtml === 'undefined', 'escapeHtml must stay inside IIFE scope');
    assert(typeof sandbox.expandedIds === 'undefined', 'expandedIds must stay inside IIFE scope');
  });

  await test('extract_details_grounded_and_unknown_markers', async () => {
    const { api } = createSandbox();

    // 1. 完整元数据模型（vids-video + 已测试）
    const vidsVideo = {
      id: 'vids-video',
      gateway: 'vids2api',
      gateway_name: 'Vids2API',
      category: 'video',
      sub_category: 't2v_i2v',
      sub_category_label: '文/图生视频',
      tier: 'A',
      tags: ['免积分', 'Vids配额', '免打码'],
      use_case: 'Google Vids 免打码视频模型，支持 3~15 秒文/图/多参考/延长生成',
      health: {
        status: 'passed',
        label: '样本通过',
        checked_at: '2026-12-24T05:10:00+00:00',
        message: 'vids_media:prompt: 已取得预期类型响应',
      },
      min_images: 0,
      max_images: 4,
      supported_params: {
        endpoint: '/v1/videos',
        aspect_ratios: ['16:9', '9:16'],
        durations: ['3', '5', '8', '10', '15'],
        default_duration: '5',
        min_images: 0,
        max_images: 4,
        supports_first_last_frame: true,
        supports_negative_prompt: true,
        supports_resolution: true,
      },
    };
    const d1 = api.extractModelDetails(vidsVideo, [vidsVideo]);
    assert(!d1.useCase.isUnknown && d1.useCase.text.includes('3~15 秒'), 'useCase populated');
    assert(!d1.refImages.isUnknown && d1.refImages.text.includes('0~4 张') && d1.refImages.text.includes('首尾帧'), 'refImages populated');
    assert(!d1.duration.isUnknown && d1.duration.text.includes('15秒') && d1.duration.text.includes('默认 5秒'), 'duration populated');
    assert(!d1.cost.isUnknown && d1.cost.type === 'account_quota' && d1.cost.label.includes('Vids'), 'cost populated');
    assert(!d1.lastTested.isUnknown && d1.lastTested.status === 'passed' && d1.lastTested.checkedAt.length === 19, 'lastTested formatted');

    // 2. 缺失费用/时长/参考图/用途/测试时间的未知模型 -> 全部显式标注「未知」
    const mystery = {
      id: 'mystery-video-x',
      gateway: 'custom_gw',
      gateway_name: '自定义网关',
      category: 'video',
      tags: [],
    };
    const d2 = api.extractModelDetails(mystery, [mystery]);
    assert(d2.useCase.isUnknown && d2.useCase.text === '未知', 'missing useCase marked unknown');
    assert(d2.refImages.isUnknown && d2.refImages.text === '未知', 'missing refImages marked unknown');
    assert(d2.duration.isUnknown && d2.duration.text.includes('未知'), 'missing duration marked unknown');
    assert(d2.cost.isUnknown && d2.cost.label.includes('未知') && d2.cost.badgeText === '费用未知', 'missing cost marked unknown');
    assert(d2.lastTested.isUnknown && d2.lastTested.text === '未知', 'missing lastTested marked unknown');

    // 3. Flow 耗积分 + 必填参考图 I2V
    const flowI2v = {
      id: 'veo-3.1-fast-i2v',
      gateway: 'flow2api',
      category: 'video',
      tags: ['耗积分'],
      use_case: '首尾帧图生视频',
      health: { status: 'untested', label: '未测试', message: '模型目录可见不代表生成可用' },
      supported_params: {
        endpoint: '/v1/videos',
        aspect_ratios: [],
        durations: [],
        min_images: 1,
        max_images: 2,
        supports_first_last_frame: true,
      },
    };
    const d3 = api.extractModelDetails(flowI2v, [flowI2v]);
    assert(d3.cost.type === 'credits' && d3.cost.badgeText === '耗积分', 'flow credits detected');
    assert(d3.refImages.text.includes('必填 1~2 张') && d3.refImages.text.includes('首尾帧'), 'i2v required images');
    assert(d3.duration.isUnknown, 'flow empty durations marked unknown');
    assert(d3.lastTested.isUnknown && d3.lastTested.text === '未测试', 'untested marked clearly');

    // 4. Colab CPU 免费 & GPU T4 & rmbg images=true(上限未知)
    const colabGif = {
      id: 'colab/video-to-gif',
      gateway: 'colab',
      category: 'image',
      compute_tier: 'CPU',
      tags: ['Colab', 'CPU免费'],
      use_case: '视频转 GIF',
      health: { state: 'ready' },
      min_images: 0,
      max_images: 0,
      supported_params: { endpoint: '/v1/images/tasks', source_videos: true, duration: true, fps: [8, 12], boomerang: true },
    };
    const d4 = api.extractModelDetails(colabGif, [colabGif]);
    assert(d4.cost.type === 'colab_cpu' && d4.cost.label.includes('0 CU'), 'colab cpu free');
    assert(!d4.duration.isUnknown && d4.duration.text.includes('自定义时长'), 'gif supports custom duration even though category=image');
    assert(d4.refImages.text.includes('source_videos'), 'gif refImages notes source_videos');
    assert(d4.lastTested.isUnknown && d4.lastTested.text === '未知', 'colab state=ready without checked_at marked unknown');

    const colabRmbg = {
      id: 'colab/rmbg',
      gateway: 'colab',
      category: 'image',
      compute_tier: 'T4',
      tags: ['Colab', 'GPU:T4'],
      use_case: '透明背景抠图',
      min_images: 0,
      max_images: 0,
      supported_params: { endpoint: '/v1/images/tasks', images: true, gpu: ['T4', 'CPU'] },
    };
    const d5 = api.extractModelDetails(colabRmbg, [colabRmbg]);
    assert(d5.cost.type === 'colab_gpu' && d5.cost.label.includes('T4'), 'colab T4 gpu');
    assert(!d5.refImages.isUnknown && d5.refImages.text.includes('张数上限未知'), 'rmbg images=true handled accurately');
    assert(!d5.duration.applicable && d5.duration.text.includes('不适用'), 'image without duration is not applicable');

    // 5. 智能路由 auto/*：无免积分优先标签则费用标未知，有候选实测时间则在 basis 提示
    const aliasChat = {
      id: 'auto/chat-best',
      is_alias: true,
      gateway: 'auto',
      category: 'text',
      tags: ['智能路由', '自动容灾'],
      use_case: '旗舰推理路由',
      targets: ['vids-video'],
      min_images: 0,
      max_images: 4,
    };
    const d6 = api.extractModelDetails(aliasChat, [aliasChat, vidsVideo]);
    assert(d6.cost.isUnknown && d6.cost.label.includes('未知'), 'alias without cost tag marked unknown');
    assert(d6.lastTested.isUnknown && d6.lastTested.basis.includes('vids-video'), 'alias surfaces latest candidate test basis');

    const aliasVideo = {
      id: 'auto/video-best',
      is_alias: true,
      gateway: 'auto',
      category: 'video',
      tags: ['智能路由', '免积分优先'],
      use_case: '免积分优先视频路由',
      targets: ['vids-video'],
    };
    const d7 = api.extractModelDetails(aliasVideo, [aliasVideo, vidsVideo]);
    assert(!d7.cost.isUnknown && d7.cost.type === 'routed_free_first', 'alias with 免积分优先 recognized');
  });

  await test('build_examples_from_supported_params_and_key_masking', async () => {
    const { api } = createSandbox();
    const FAKE_KEY = 'fake-demo-secret-key-987654321';
    const gwReady = { ready: true, baseUrl: 'http://127.0.0.1:18999/v1', apiKey: FAKE_KEY };
    const gwFailed = { ready: false, baseUrl: 'http://127.0.0.1:18999/v1', apiKey: FAKE_KEY };

    // 1. vids-video: duration + aspect_ratio + resolution + negative_prompt + 异步轮询
    const vidsEx = api.buildModelExample({
      id: 'vids-video',
      category: 'video',
      supported_params: {
        endpoint: '/v1/videos',
        aspect_ratios: ['16:9', '9:16'],
        durations: ['3', '5', '8', '10', '15'],
        default_duration: '5',
        min_images: 0,
        max_images: 4,
        supports_negative_prompt: true,
        supports_resolution: true,
      },
    }, gwReady);
    assert(vidsEx.endpoint === '/v1/videos' && vidsEx.isAsyncTask, 'vids video endpoint');
    assert(vidsEx.payload.aspect_ratio === '16:9', 'aspect_ratio from supported_params');
    assert(vidsEx.payload.duration === '5', 'default duration selected');
    assert(vidsEx.payload.images === undefined, 'optional images omitted when min_images=0');
    assert(!vidsEx.curlDisplay.includes(FAKE_KEY), 'curlDisplay MUST mask raw API key');
    assert(vidsEx.curlCopy.includes(FAKE_KEY), 'curlCopy includes real key when gateway ready');
    assert(vidsEx.curlDisplay.includes('/v1/videos/<任务id>'), 'async poll hint present');

    // 2. gateway 未就绪时不泄露旧 key
    const failedEx = api.buildModelExample({ id: 'vids-video', category: 'video' }, gwFailed);
    assert(!failedEx.curlCopy.includes(FAKE_KEY), 'failed gateway MUST NOT leak stale key on copy');
    assert(failedEx.curlCopy.includes('<YOUR_API_KEY>'), 'placeholder used when gateway not ready');

    // 3. Extend 模型必填 video_media_id；I2V 模型必填 images；Muse 视频不伪造 duration
    const extEx = api.buildModelExample({
      id: 'omni-1.2-flash-extend',
      category: 'video',
      requires_video_id: true,
      supported_params: { endpoint: '/v1/videos', requires_video_id: true, durations: [] },
    }, gwReady);
    assert(Boolean(extEx.payload.video_media_id), 'extend requires video_media_id');
    assert(extEx.payload.duration === undefined, 'no fake duration when durations empty');

    const i2vEx = api.buildModelExample({
      id: 'veo-3.1-fast-i2v',
      category: 'video',
      supported_params: { endpoint: '/v1/videos', min_images: 1, max_images: 2 },
    }, gwReady);
    assert(Array.isArray(i2vEx.payload.images) && i2vEx.payload.images.length === 1, 'i2v includes 1 required ref image');

    // 4. Colab Whisper multipart & Voice Clone /v1/audio/speech
    const asrEx = api.buildModelExample({
      id: 'colab/whisper-srt',
      category: 'audio',
      supported_params: { endpoint: '/v1/audio/transcriptions', language: true, gpu: ['CPU', 'T4'] },
    }, gwReady);
    assert(asrEx.contentType === 'multipart/form-data', 'whisper uses multipart');
    assert(asrEx.curlDisplay.includes('-F "file=@sample.wav"') && asrEx.curlDisplay.includes('-F "language=zh"'), 'whisper form flags');

    const vcEx = api.buildModelExample({
      id: 'colab/voice-clone',
      category: 'audio',
      supported_params: { endpoint: '/v1/audio/speech', reference_audio: true, reference_text: true, gpu: ['T4'] },
    }, gwReady);
    assert(vcEx.endpoint === '/v1/audio/speech', 'voice-clone endpoint');
    assert(Boolean(vcEx.payload.input) && Boolean(vcEx.payload.reference_audio) && Boolean(vcEx.payload.reference_text), 'voice-clone params');
  });

  await test('render_expand_switch_copy_and_xss_safety', async () => {
    const { api, clipboardWrites } = createSandbox();
    const container = new FakeElement('div');
    const FAKE_KEY = 'fake-key-for-render-copy-123456';
    const xssModel = {
      id: 'demo/<img onerror=alert(1)>',
      gateway: 'muse2api',
      gateway_name: 'Muse2API',
      category: 'image',
      sub_category_label: '通用生图',
      tier: 'S',
      tags: ['免积分'],
      use_case: '<script>evil()</script>插画生图',
      supported_params: {
        endpoint: '/v1/images/tasks',
        aspect_ratios: ['16:9', '1:1'],
        durations: [],
        min_images: 0,
        max_images: 4,
        supports_n: true,
        supports_negative_prompt: true,
      },
    };
    const toasts = [];
    const opts = {
      allModels: [xssModel],
      gateway: { ready: true, baseUrl: 'http://127.0.0.1:18999/v1', apiKey: FAKE_KEY },
      toast: (msg, ok) => toasts.push({ msg, ok }),
    };

    api.renderModels(container, [xssModel], opts);
    assert(!container.innerHTML.includes('<script>evil()'), 'XSS must be escaped');
    assert(!container.innerHTML.includes('<img onerror='), 'model id XSS must be escaped');
    assert(container.innerHTML.includes('aria-expanded="false"'), 'collapsed by default');

    // 展开详情
    container.dispatch('click', {
      target: new FakeElement('button', { mdAction: 'toggle-detail', modelId: xssModel.id }),
    });
    assert(container.innerHTML.includes('aria-expanded="true"'), 'expanded after toggle');
    assert(container.innerHTML.includes('supported_params'), 'detail panel renders supported_params');
    assert(!container.innerHTML.includes(FAKE_KEY), 'expanded curl display must still mask API key');

    // 复制 curl -> 剪贴板写入真实 Key
    container.dispatch('click', {
      target: new FakeElement('button', { mdAction: 'copy-example', modelId: xssModel.id, exampleMode: 'curl' }),
    });
    await new Promise((r) => setTimeout(r, 5));
    assert(clipboardWrites.length === 1 && clipboardWrites[0].includes(FAKE_KEY), 'copy curl writes real key');

    // 切换到 JSON 并复制 JSON（无密钥）
    container.dispatch('click', {
      target: new FakeElement('button', { mdAction: 'switch-example', modelId: xssModel.id, exampleMode: 'json' }),
    });
    container.dispatch('click', {
      target: new FakeElement('button', { mdAction: 'copy-example', modelId: xssModel.id, exampleMode: 'json' }),
    });
    await new Promise((r) => setTimeout(r, 5));
    const parsedJson = JSON.parse(clipboardWrites[1]);
    assert(parsedJson.model === xssModel.id && parsedJson.aspect_ratio === '16:9' && parsedJson.n === 1, 'copied JSON matches supported_params');
    assert(!clipboardWrites[1].includes(FAKE_KEY), 'JSON body contains no API key');

    // 空列表提示
    api.renderModels(container, [], opts);
    assert(container.innerHTML.includes('没有匹配的模型'), 'empty list fallback');
  });

  console.log(JSON.stringify({ ok: true, passed }));
}

main().catch((err) => {
  console.error(err && err.stack ? err.stack : String(err));
  process.exit(1);
});
"""


NODE_BEEFTV_CONTRACT_HARNESS = r"""
const fs = require('fs');
const vm = require('vm');
const path = require('path');
const { pathToFileURL } = require('url');

async function main() {
  const providerPath = process.argv[1];
  const modelDetailsPath = process.argv[2];
  const fixtureJson = fs.readFileSync(process.argv[3], 'utf8');
  const fixture = JSON.parse(fixtureJson);

  // 加载 ui/model_details.js
  const mdCode = fs.readFileSync(modelDetailsPath, 'utf8');
  const mdSandbox = { console, Math, Date, Number, String, Boolean, Array, Object, Map, Set, WeakMap, WeakSet, JSON, RegExp };
  mdSandbox.window = mdSandbox;
  mdSandbox.globalThis = mdSandbox;
  vm.runInNewContext(mdCode, mdSandbox, { filename: path.basename(modelDetailsPath) });
  const mdApi = mdSandbox.PrismGateModelDetails;

  // 导入真实 BeefTV provider.mjs（ES Module）
  const providerMod = await import(pathToFileURL(providerPath).href);
  const provider = providerMod.default || providerMod;

  const capturedSubmissions = [];
  let pollPayload = null;

  globalThis.fetch = async (url, init = {}) => {
    const parsed = new URL(url);
    if (parsed.pathname === '/v1/models') {
      return {
        ok: true,
        status: 200,
        text: async () => JSON.stringify({ object: 'list', data: fixture.models }),
      };
    }
    if ((init.method || 'GET').toUpperCase() === 'POST') {
      const body = init.body ? JSON.parse(init.body) : {};
      capturedSubmissions.push({ path: parsed.pathname, body });
      return {
        ok: true,
        status: 200,
        text: async () => JSON.stringify({ id: 'task-contract-001', status: 'queued' }),
      };
    }
    if (parsed.pathname.includes('/task-contract-001')) {
      return {
        ok: true,
        status: 200,
        text: async () => JSON.stringify(pollPayload),
      };
    }
    return { ok: false, status: 404, text: async () => JSON.stringify({ error: 'not found' }) };
  };

  const ctx = {
    config: { baseUrl: 'http://127.0.0.1:18999', apiKey: 'contract-fake-key-001' },
    log: () => {},
  };

  // 1. 验证 provider.models() 能正确消费聚合后的 /v1/models
  const listed = await provider.models(ctx);

  // 2. 对每类媒体场景调用 provider.submit() 并与 model_details.js 产物对比
  const submitReports = [];
  for (const sc of fixture.scenarios) {
    const beforeLen = capturedSubmissions.length;
    const subRes = await provider.submit(sc.request, ctx);
    const sent = capturedSubmissions[beforeLen];
    const mdEx = mdApi.buildModelExample(sc.model, { ready: false });
    submitReports.push({
      name: sc.name,
      submitStatus: subRes.status,
      providerPath: sent ? sent.path : '',
      providerBody: sent ? sent.body : null,
      detailsEndpoint: mdEx.endpoint,
      detailsPayload: mdEx.payload,
    });
  }

  // 3. 验证 provider.query() 对 GatewayManager 异步状态协议的解析
  const queryChecks = [];
  const queryCases = [
    { name: 'processing', payload: { id: 'task-contract-001', status: 'processing' }, expectedStatus: 'processing' },
    { name: 'failed', payload: { id: 'task-contract-001', status: 'failed', error: 'quota exceeded' }, expectedStatus: 'failed' },
    { name: 'cancelled', payload: { id: 'task-contract-001', status: 'cancelled', error: '用户已取消' }, expectedStatus: 'cancelled' },
    {
      name: 'succeeded_video_with_media_id',
      payload: {
        id: 'task-contract-001',
        status: 'succeeded',
        videos: ['https://example.com/out.mp4'],
        video_media_id: 'vids_media_999',
      },
      expectedStatus: 'succeeded',
    },
  ];
  for (const qc of queryCases) {
    pollPayload = qc.payload;
    const qRes = await provider.query('task-contract-001', { capability: 'video', model: 'vids-video' }, ctx);
    queryChecks.push({ name: qc.name, expectedStatus: qc.expectedStatus, actual: qRes });
  }

  console.log(JSON.stringify({ ok: true, listed, submitReports, queryChecks }));
}

main().catch((err) => {
  console.error(err && err.stack ? err.stack : String(err));
  process.exit(1);
});
"""


class ModelCatalogMetadataTests(unittest.TestCase):
    def test_cost_type_grounded_for_known_gateways_and_unknown_for_unlisted(self):
        flow_meta = model_catalog.classify_model_meta("flow2api", "omni-1.2-flash")
        self.assertEqual(flow_meta["cost_type"], "credits")
        self.assertIn("耗积分", flow_meta["tags"])

        music_meta = model_catalog.classify_model_meta("flowmusic2api", "lyria-4")
        self.assertEqual(music_meta["cost_type"], "credits")
        self.assertIn("耗积分", music_meta["tags"])

        vids_meta = model_catalog.classify_model_meta("vids2api", "vids-video")
        self.assertEqual(vids_meta["cost_type"], "account_quota")
        self.assertIn("免积分", vids_meta["tags"])
        self.assertIn("Vids配额", vids_meta["tags"])
        self.assertEqual(vids_meta["tier"], "A")
        self.assertNotIn("旧代兼容", vids_meta["tags"])

        muse_meta = model_catalog.classify_model_meta("muse2api", "muse-image-2.0")
        self.assertEqual(muse_meta["cost_type"], "free_quota")
        self.assertIn("免积分", muse_meta["tags"])

        # 未知/自定义网关不得臆断「免积分」或「耗积分」
        unknown_meta = model_catalog.classify_model_meta("unknown_custom_gw", "demo-x-video")
        self.assertEqual(unknown_meta["cost_type"], "unknown")
        self.assertEqual(unknown_meta["cost_label"], "未知")
        self.assertNotIn("免积分", unknown_meta["tags"])
        self.assertNotIn("耗积分", unknown_meta["tags"])

    def test_supported_params_clean_values_and_endpoint_declarations(self):
        muse_img = model_catalog.classify_model_meta("muse2api", "muse-image-2.0")
        # meta["aspect_ratios"] 仍保留空串供测试弹窗下拉默认项兼容
        self.assertIn("", muse_img["aspect_ratios"])
        # supported_params["aspect_ratios"] 必须已清洗空串
        self.assertNotIn("", muse_img["supported_params"]["aspect_ratios"])
        self.assertEqual(muse_img["supported_params"]["endpoint"], "/v1/images/tasks")

        vids_vid = model_catalog.classify_model_meta("vids2api", "vids-video")
        self.assertEqual(vids_vid["supported_params"]["endpoint"], "/v1/videos")
        self.assertEqual(vids_vid["supported_params"]["durations"], ["3", "5", "8", "10", "15"])
        self.assertEqual(vids_vid["supported_params"]["default_duration"], "5")
        self.assertTrue(vids_vid["supported_params"]["supports_first_last_frame"])

        muse_vid = model_catalog.classify_model_meta("muse2api", "muse-video-2.0")
        self.assertEqual(muse_vid["supported_params"]["durations"], [])
        self.assertIn("暂不提供自定义时长", muse_vid["supported_params"]["parameter_note"])

        vids_tts = model_catalog.classify_model_meta("vids2api", "vids-speech")
        self.assertEqual(vids_tts["tier"], "A")
        self.assertEqual(vids_tts["supported_params"]["endpoint"], "/v1/audio/tasks")
        self.assertTrue(vids_tts["supported_params"]["supports_voice"])

        asr_meta = model_catalog.classify_model_meta("aistudio2api", "gemini-transcribe-1")
        self.assertEqual(asr_meta["supported_params"]["endpoint"], "/v1/audio/transcriptions")


class ModelDetailsJsBehaviorTests(unittest.TestCase):
    def test_model_details_js_syntax_and_behavior(self):
        chk = subprocess.run(
            ["node", "--check", str(UI_DIR / "model_details.js")],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
            check=False,
        )
        self.assertEqual(chk.returncode, 0, msg=f"model_details.js 语法检查失败:\n{chk.stderr}")

        proc = subprocess.run(
            ["node", "-e", NODE_UNIT_HARNESS, str(UI_DIR / "model_details.js")],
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
                "independent_scope_no_global_leak",
                "extract_details_grounded_and_unknown_markers",
                "build_examples_from_supported_params_and_key_masking",
                "render_expand_switch_copy_and_xss_safety",
            },
        )


class BeefTVParameterContractTests(unittest.TestCase):
    """与真实 BeefTV 插件 provider.mjs 的跨仓参数契约测试（无兄弟仓时自动跳过）。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.health_patch = patch.object(model_health, "PATH", str(Path(self.temp.name) / "health.json"))
        self.lifecycle_patch = patch.object(model_health, "LIFECYCLE_PATH", str(Path(self.temp.name) / "lifecycle.json"))
        self.health_patch.start()
        self.lifecycle_patch.start()
        with model_catalog._MODELS_CACHE_LOCK:
            model_catalog._MODELS_CACHE.clear()
        v1_gateway.invalidate_model_index()

    def tearDown(self):
        self.health_patch.stop()
        self.lifecycle_patch.stop()
        self.temp.cleanup()

    def test_contract_with_real_beeftv_provider_mjs(self):
        if not BEEFTV_PROVIDER_PATH.is_file():
            self.skipTest(f"未检测到兄弟仓 BeefTV 插件（{BEEFTV_PROVIDER_PATH}），跳过跨仓参数契约测试")
        services = [
            {"id": "aistudio2api", "name": "AIStudio2API", "port": 2048, "default_test_model": "gemini-3.8-flash"},
            {"id": "gemini2api", "name": "Gemini2API", "port": 8007, "default_test_model": "gemini-3.8-flash"},
            {"id": "flowmusic2api", "name": "FlowMusic2API", "port": 8008, "default_test_model": "lyria-4"},
            {"id": "flow2api", "name": "Flow2API", "port": 8009, "default_test_model": "omni-1.2-flash"},
            {"id": "vids2api", "name": "Vids2API", "port": 8687, "default_test_model": "vids-video"},
            {"id": "muse2api", "name": "Muse2API", "port": 18610, "default_test_model": "muse-image-2.0"},
        ]
        body_by_port = {
            2048: {"data": [{"id": "gemini-3.8-flash"}, {"id": "gemini-nano-banana-3"}, {"id": "gemini-3.8-flash-tts"}]},
            8007: {"data": [{"id": "gemini-3.1-flash-image"}]},
            8008: {"data": [{"id": "lyria-4"}]},
            8009: {"data": [{"id": "omni-1.2-flash"}, {"id": "veo-3.1-fast-i2v"}, {"id": "omni-1.2-flash-extend"}]},
            8687: {"data": [{"id": "vids-image"}, {"id": "vids-video"}, {"id": "vids-speech"}]},
            18610: {"data": [{"id": "muse-image-2.0"}, {"id": "muse-video-2.0"}]},
        }

        class FakeResp:
            def __init__(self, body):
                self.status = 200
                self._raw = json.dumps(body).encode("utf-8")
            def read(self):
                return self._raw

        class FakeConn:
            def __init__(self, host, port, timeout=None):
                self.port = port
            def request(self, method, path, headers=None):
                return None
            def getresponse(self):
                return FakeResp(body_by_port.get(self.port, {"data": []}))
            def close(self):
                return None

        with (
            patch("core.model_catalog.http.client.HTTPConnection", FakeConn),
            patch("core.account_probe.get_gateway_tier_capabilities", return_value={}),
        ):
            agg = v1_gateway.aggregate_models(services, lambda _id: "k")

        models_by_id = {m["id"]: m for m in agg["data"]}
        self.assertIn("vids-video", models_by_id)
        self.assertIn("muse-image-2.0", models_by_id)
        self.assertIn("veo-3.1-fast-i2v", models_by_id)
        self.assertIn("omni-1.2-flash-extend", models_by_id)
        self.assertIn("lyria-4", models_by_id)
        self.assertIn("vids-speech", models_by_id)

        scenarios = [
            {
                "name": "image_muse",
                "kind": "image",
                "service_id": "muse2api",
                "model": models_by_id["muse-image-2.0"],
                "request": {
                    "capability": "image",
                    "model": "muse-image-2.0",
                    "prompt": "watercolor cat",
                    "images": [{"url": "https://example.com/a.png"}],
                    "aspectRatio": "16:9",
                    "resolution": "1080p",
                    "imageCount": 2,
                    "negativePrompt": "blurry",
                },
            },
            {
                "name": "video_vids",
                "kind": "video",
                "service_id": "vids2api",
                "model": models_by_id["vids-video"],
                "request": {
                    "capability": "video",
                    "model": "vids-video",
                    "prompt": "ocean sunset",
                    "aspectRatio": "16:9",
                    "duration": "5",
                    "resolution": "1080p",
                    "negativePrompt": "watermark",
                },
            },
            {
                "name": "video_i2v_first_last_frame",
                "kind": "video",
                "service_id": "flow2api",
                "model": models_by_id["veo-3.1-fast-i2v"],
                "request": {
                    "capability": "video",
                    "model": "veo-3.1-fast-i2v",
                    "prompt": "smooth camera zoom",
                    "extra": {
                        "first_frame": {"url": "https://example.com/first.png"},
                        "last_frame": {"url": "https://example.com/last.png"},
                    },
                },
            },
            {
                "name": "video_extend_media_id",
                "kind": "video",
                "service_id": "flow2api",
                "model": models_by_id["omni-1.2-flash-extend"],
                "request": {
                    "capability": "video",
                    "model": "omni-1.2-flash-extend",
                    "prompt": "continue motion",
                    "videoMediaId": "media_gen_12345",
                },
            },
            {
                "name": "audio_music_lyria",
                "kind": "audio",
                "service_id": "flowmusic2api",
                "model": models_by_id["lyria-4"],
                "request": {
                    "capability": "audio",
                    "model": "lyria-4",
                    "prompt": "rainy night jazz",
                    "output": {"count": 1},
                },
            },
            {
                "name": "audio_tts_vids",
                "kind": "audio",
                "service_id": "vids2api",
                "model": models_by_id["vids-speech"],
                "request": {
                    "capability": "audio",
                    "model": "vids-speech",
                    "prompt": "Hello PrismGate",
                    "voice": "Puck",
                },
            },
        ]

        fixture_path = Path(self.temp.name) / "contract_fixture.json"
        fixture_path.write_text(
            json.dumps({"models": agg["data"], "scenarios": scenarios}, ensure_ascii=False),
            encoding="utf-8",
        )

        proc = subprocess.run(
            [
                "node",
                "-e",
                NODE_BEEFTV_CONTRACT_HARNESS,
                str(BEEFTV_PROVIDER_PATH),
                str(UI_DIR / "model_details.js"),
                str(fixture_path),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=25,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            msg=f"BeefTV 契约测试执行失败:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )
        result = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertTrue(result.get("ok"))

        # 1. 验证 provider.models() 消费结果：仅含媒体能力，排序正确，含费用标识
        listed = result["listed"]
        self.assertGreater(len(listed), 0)
        listed_by_id = {x["id"]: x for x in listed}
        self.assertNotIn("gemini-3.8-flash", listed_by_id)
        self.assertEqual(listed_by_id["vids-video"]["capability"], "video")
        self.assertEqual(listed_by_id["lyria-4"]["capability"], "audio")
        self.assertIn("耗积分", listed_by_id["lyria-4"]["displayName"])
        self.assertIn("免积分", listed_by_id["muse-image-2.0"]["displayName"])
        # auto/* 智能路由应排在前面
        self.assertTrue(listed[0]["id"].startswith("auto/"))

        # 2. 验证每个场景：BeefTV 发送路径与 model_details.js 端点一致，且双方请求体均通过 v1_gateway.normalize_media_params
        sc_by_name = {s["name"]: s for s in scenarios}
        for rep in result["submitReports"]:
            sc = sc_by_name[rep["name"]]
            self.assertEqual(rep["submitStatus"], "pending", rep)
            self.assertEqual(rep["providerPath"], rep["detailsEndpoint"], f"{rep['name']} 端点不一致")

            meta = model_catalog.classify_model_meta(sc["service_id"], sc["model"]["id"])
            # 真实 BeefTV 请求体必须通过 GatewayManager 归一化校验
            norm_provider = v1_gateway.normalize_media_params(rep["providerBody"], meta, sc["kind"])
            self.assertEqual(norm_provider["prompt"], sc["request"]["prompt"])
            # model_details.js 生成的示例 JSON 也必须通过 GatewayManager 归一化校验
            norm_details = v1_gateway.normalize_media_params(rep["detailsPayload"], meta, sc["kind"])
            self.assertTrue(norm_details["prompt"])

            # 检查 model_details.js 生成的每个标准媒体字段名都属于 BeefTV provider.mjs 支持的协议键集合
            beeftv_wire_keys = {
                "model", "prompt", "images", "aspect_ratio", "duration",
                "resolution", "quality", "n", "video_media_id", "service_id",
                "negative_prompt", "first_frame", "last_frame", "voice",
            }
            for key in rep["detailsPayload"].keys():
                self.assertIn(key, beeftv_wire_keys, f"{rep['name']} 示例生成了未对齐的字段: {key}")

        # 3. 验证 query() 状态契约
        for qc in result["queryChecks"]:
            self.assertEqual(qc["actual"]["status"], qc["expectedStatus"], qc)
            if qc["name"] == "succeeded_video_with_media_id":
                self.assertEqual(qc["actual"]["result"]["meta"]["video_media_id"], "vids_media_999")

    def test_all_colab_virtual_model_examples_pass_v1_gateway_validation(self):
        """验证所有 Colab 虚拟模型在 model_details.js 中生成的示例字段均可被 v1_gateway 接收。"""
        colab_models = colab_studio.list_virtual_models()
        node_code = r"""
const fs = require('fs');
const vm = require('vm');
const mdCode = fs.readFileSync(process.argv[1], 'utf8');
const models = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const sb = { console, Math, Date, Number, String, Boolean, Array, Object, Map, Set, WeakMap, WeakSet, JSON, RegExp };
sb.window = sb; sb.globalThis = sb;
vm.runInNewContext(mdCode, sb);
const out = models.map((m) => ({
  id: m.id,
  category: m.category,
  example: sb.PrismGateModelDetails.buildModelExample(m, { ready: false }),
}));
console.log(JSON.stringify(out));
"""
        fp = Path(self.temp.name) / "colab_models.json"
        fp.write_text(json.dumps(colab_models, ensure_ascii=False), encoding="utf-8")
        proc = subprocess.run(
            ["node", "-e", node_code, str(UI_DIR / "model_details.js"), str(fp)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        items = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertEqual(len(items), len(colab_models))
        by_id = {m["id"]: m for m in colab_models}
        for item in items:
            m = by_id[item["id"]]
            ex = item["example"]
            self.assertEqual(ex["endpoint"], m["supported_params"]["endpoint"])
            if ex["endpoint"] in ("/v1/images/tasks", "/v1/videos", "/v1/audio/tasks"):
                kind = "image" if ex["endpoint"] == "/v1/images/tasks" else ("video" if ex["endpoint"] == "/v1/videos" else "audio")
                norm = v1_gateway.normalize_media_params(ex["payload"], m, kind)
                self.assertTrue(norm["prompt"])


if __name__ == "__main__":
    unittest.main()

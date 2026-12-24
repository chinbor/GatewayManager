/* PrismGate 选模型 · 模型详情与 supported_params 示例模块（独立作用域，加载于 app.js 之后） */
(function (global) {
  'use strict';

  const DEFAULT_CAT_LABELS = {
    text: '文本',
    image: '图片',
    video: '视频',
    music: '音乐',
    audio: '音频',
  };

  const DEFAULT_BASE_URL = 'http://127.0.0.1:18999/v1';
  const PLACEHOLDER_KEY = '<YOUR_API_KEY>';

  const expandedIds = new Set();
  const exampleModeById = new Map();
  const containerContextMap = new WeakMap();
  const boundContainers = new WeakSet();

  function escapeHtml(value) {
    return String(value ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function defaultMaskApiKey(key) {
    const raw = String(key || '').trim();
    if (!raw) return PLACEHOLDER_KEY;
    if (raw.length <= 4) return '••••••••';
    if (raw.length <= 10) return `${raw.slice(0, 2)}••••••${raw.slice(-2)}`;
    return `${raw.slice(0, 6)}••••••••${raw.slice(-4)}`;
  }

  function cleanStringList(raw) {
    if (!Array.isArray(raw)) return [];
    const seen = new Set();
    const out = [];
    for (const item of raw) {
      const s = String(item ?? '').trim();
      if (s && !seen.has(s)) {
        seen.add(s);
        out.push(s);
      }
    }
    return out;
  }

  function toFiniteInt(value) {
    if (value === null || value === undefined || value === '') return null;
    if (typeof value === 'boolean') return null;
    const n = Number(value);
    if (!Number.isFinite(n) || n < 0) return null;
    return Math.trunc(n);
  }

  function formatTimestamp(raw) {
    if (raw === null || raw === undefined || raw === '') return '';
    let dt;
    if (typeof raw === 'number' && Number.isFinite(raw)) {
      dt = new Date(raw > 1e12 ? raw : raw * 1000);
    } else {
      dt = new Date(String(raw));
    }
    if (Number.isNaN(dt.getTime())) return '';
    const pad = (n) => String(n).padStart(2, '0');
    return (
      `${dt.getFullYear()}-${pad(dt.getMonth() + 1)}-${pad(dt.getDate())} ` +
      `${pad(dt.getHours())}:${pad(dt.getMinutes())}:${pad(dt.getSeconds())}`
    );
  }

  function resolveEndpoint(model) {
    const sp = (model && typeof model.supported_params === 'object' && model.supported_params) || {};
    const explicit = String(sp.endpoint || '').trim();
    if (explicit) {
      return explicit.startsWith('/') ? explicit : `/${explicit}`;
    }
    const cat = String((model && model.category) || '').toLowerCase();
    const sub = String((model && model.sub_category) || '').toLowerCase();
    const id = String((model && model.id) || '').toLowerCase();
    if (cat === 'image') return '/v1/images/tasks';
    if (cat === 'video') return '/v1/videos';
    if (cat === 'music') return '/v1/audio/tasks';
    if (cat === 'audio') {
      if (sub === 'asr' || id.includes('whisper') || id.includes('transcribe')) {
        return '/v1/audio/transcriptions';
      }
      return '/v1/audio/tasks';
    }
    if (cat === 'text' && (sub === 'transcribe' || id.includes('transcribe'))) {
      return '/v1/audio/transcriptions';
    }
    return '/v1/chat/completions';
  }

  function resolveUseCase(model) {
    const useCase = String((model && model.use_case) || '').trim();
    const desc = String((model && model.desc) || '').trim();
    const subLabel = String((model && model.sub_category_label) || '').trim();
    const targets = Array.isArray(model && model.targets) ? cleanStringList(model.targets) : [];

    if (useCase) {
      return {
        text: useCase,
        isUnknown: false,
        basis: model && model.is_alias ? '依据智能场景路由定义' : '依据模型目录能力画像',
        targets,
      };
    }
    if (desc) {
      return {
        text: desc,
        isUnknown: false,
        basis: '依据上游模型描述',
        targets,
      };
    }
    if (subLabel) {
      return {
        text: subLabel,
        isUnknown: false,
        basis: '仅声明二级能力分类，未提供详细用途说明',
        targets,
      };
    }
    return {
      text: '未知',
      isUnknown: true,
      basis: '模型元数据未提供用途说明',
      targets,
    };
  }

  function resolveRefImages(model) {
    const sp = (model && typeof model.supported_params === 'object' && model.supported_params) || {};
    const minVal = toFiniteInt(sp.min_images !== undefined ? sp.min_images : model && model.min_images);
    const maxVal = toFiniteInt(sp.max_images !== undefined ? sp.max_images : model && model.max_images);
    const spImages = sp.images === true;
    const requiresVideoId = Boolean(sp.requires_video_id || (model && model.requires_video_id));
    const supportsFirstLast = Boolean(sp.supports_first_last_frame);
    const requiresSourceVideo = sp.source_videos === true;
    const isAlias = Boolean(model && model.is_alias);

    if (spImages && (maxVal === null || maxVal === 0) && (minVal === null || minVal === 0)) {
      return {
        text: '支持图片输入（张数上限未知）',
        isUnknown: false,
        basis: '依据 supported_params.images=true，未声明具体张数上限',
        min: 0,
        max: null,
        supportsFirstLastFrame: supportsFirstLast,
      };
    }

    if (minVal !== null || maxVal !== null) {
      const min = minVal !== null ? minVal : 0;
      const max = maxVal !== null ? maxVal : min;
      let text;
      if (min === 0 && max === 0) {
        if (requiresVideoId) {
          text = '不支持参考图（0 张，需传 video_media_id）';
        } else if (requiresSourceVideo) {
          text = '不支持参考图（0 张，需传 source_videos）';
        } else {
          text = '不支持参考图（0 张）';
        }
      } else if (min === 0 && max > 0) {
        text = `可选 0~${max} 张${supportsFirstLast ? '（支持首尾帧）' : ''}`;
      } else if (min > 0 && max <= min) {
        text = `必填 ${min} 张`;
      } else {
        text = `必填 ${min}~${max} 张${supportsFirstLast ? '（支持首尾帧）' : ''}`;
      }
      return {
        text,
        isUnknown: false,
        basis: isAlias
          ? '智能路由参考范围，实际张数限制以命中的目标模型为准'
          : '依据 supported_params / 模型目录声明的 min_images 与 max_images',
        min,
        max,
        supportsFirstLastFrame: supportsFirstLast,
      };
    }

    return {
      text: '未知',
      isUnknown: true,
      basis: '模型元数据未声明参考图数量限制',
      min: null,
      max: null,
      supportsFirstLastFrame: supportsFirstLast,
    };
  }

  function resolveDuration(model) {
    const sp = (model && typeof model.supported_params === 'object' && model.supported_params) || {};
    const cat = String((model && model.category) || '').toLowerCase();
    const durations = cleanStringList(sp.durations !== undefined ? sp.durations : model && model.durations);
    const defaultDuration = String(sp.default_duration || (model && model.default_duration) || '').trim();
    const paramNote = String(sp.parameter_note || (model && model.parameter_note) || '').trim();

    if (durations.length > 0) {
      const formatted = durations.map((d) => (/^\d+(?:\.\d+)?$/.test(d) ? `${d}秒` : d));
      const defSuffix = defaultDuration
        ? `（默认 ${/^\d+(?:\.\d+)?$/.test(defaultDuration) ? `${defaultDuration}秒` : defaultDuration}）`
        : '';
      return {
        text: `${formatted.join(' / ')}${defSuffix}`,
        isUnknown: false,
        applicable: true,
        values: durations,
        defaultValue: defaultDuration,
        basis: '依据 supported_params.durations 声明的可选档位',
      };
    }

    if (sp.duration === true) {
      return {
        text: '支持自定义时长（未声明固定档位）',
        isUnknown: false,
        applicable: true,
        values: [],
        defaultValue: defaultDuration,
        basis: '依据 supported_params.duration=true（具体秒数范围由上游决定）',
      };
    }

    if (cat === 'text' || cat === 'image') {
      return {
        text: `不适用（${cat === 'image' ? '图片模型' : '文本模型'}）`,
        isUnknown: false,
        applicable: false,
        values: [],
        defaultValue: '',
        basis: '非时序媒体模型，不涉及时长参数',
      };
    }

    if (paramNote && paramNote.includes('时长')) {
      return {
        text: '未知（不支持自定义时长，由上游决定）',
        isUnknown: true,
        applicable: true,
        values: [],
        defaultValue: '',
        basis: paramNote,
      };
    }

    return {
      text: '未知（未声明可选时长，由上游决定）',
      isUnknown: true,
      applicable: true,
      values: [],
      defaultValue: '',
      basis: 'supported_params 未声明固定时长档位',
    };
  }

  function resolveCost(model) {
    const tags = Array.isArray(model && model.tags) ? cleanStringList(model.tags) : [];
    const costType = String((model && model.cost_type) || '').trim().toLowerCase();
    const costLabel = String((model && model.cost_label) || '').trim();
    const computeTier = String((model && model.compute_tier) || '').trim().toUpperCase();
    const isAlias = Boolean(model && model.is_alias);
    const requiresUltra = Boolean((model && model.requires_ultra) || tags.includes('需Ultra订阅'));
    const requiresPro = Boolean((model && model.requires_pro) || tags.includes('需Pro订阅'));
    const tierNote = requiresUltra ? '；需 Ultra 订阅权限' : (requiresPro ? '；需 Pro 订阅权限' : '');

    if (costType === 'credits') {
      return {
        type: 'credits',
        label: costLabel || '耗积分（Google Flow 积分）',
        badgeText: '耗积分',
        badgeKind: 'credits',
        isUnknown: false,
        basis: `依据模型目录费用类型 cost_type=credits${tierNote}`,
      };
    }
    if (costType === 'account_quota') {
      return {
        type: 'account_quota',
        label: costLabel || '免积分（Vids 账号配额）',
        badgeText: '免积分',
        badgeKind: 'free',
        isUnknown: false,
        basis: `依据模型目录费用类型 cost_type=account_quota${tierNote}`,
      };
    }
    if (costType === 'free_quota') {
      return {
        type: 'free_quota',
        label: costLabel || '免积分（账号配额）',
        badgeText: '免积分',
        badgeKind: 'free',
        isUnknown: false,
        basis: `依据模型目录费用类型 cost_type=free_quota${tierNote}`,
      };
    }

    if (tags.includes('耗积分')) {
      return {
        type: 'credits',
        label: '耗积分（Google Flow 积分）',
        badgeText: '耗积分',
        badgeKind: 'credits',
        isUnknown: false,
        basis: `依据模型目录标签「耗积分」${tierNote}`,
      };
    }

    if (tags.includes('CPU免费') || computeTier === 'CPU') {
      return {
        type: 'colab_cpu',
        label: '免费 CPU（0 CU 消耗）',
        badgeText: '免费 CPU',
        badgeKind: 'free',
        isUnknown: false,
        basis: `依据 Colab CPU 免费算力档位${tierNote}`,
      };
    }

    const gpuTag = tags.find((t) => /^GPU:/i.test(t));
    const gpuName = computeTier && computeTier !== 'CPU'
      ? computeTier
      : (gpuTag ? gpuTag.replace(/^GPU:/i, '').trim() : '');
    if (gpuName) {
      return {
        type: 'colab_gpu',
        label: `Colab ${gpuName} 算力（消耗计算单元 CU）`,
        badgeText: `Colab ${gpuName}`,
        badgeKind: 'gpu',
        isUnknown: false,
        basis: `依据 Colab GPU 算力档位（${gpuName}）${tierNote}`,
      };
    }

    if (tags.includes('免积分') && tags.includes('Vids配额')) {
      return {
        type: 'account_quota',
        label: '免积分（Vids 账号配额）',
        badgeText: '免积分',
        badgeKind: 'free',
        isUnknown: false,
        basis: `依据模型目录标签「免积分 / Vids配额」${tierNote}`,
      };
    }

    if (tags.includes('免积分')) {
      return {
        type: 'free_quota',
        label: '免积分（账号配额，不耗 Flow 积分）',
        badgeText: '免积分',
        badgeKind: 'free',
        isUnknown: false,
        basis: `依据模型目录标签「免积分」${tierNote}`,
      };
    }

    if (tags.includes('免积分优先')) {
      return {
        type: 'routed_free_first',
        label: '按路由目标决定（免积分优先，兜底可能耗积分）',
        badgeText: '免积分优先',
        badgeKind: 'routed',
        isUnknown: false,
        basis: `依据智能路由策略标签「免积分优先」${tierNote}`,
      };
    }

    if (isAlias) {
      return {
        type: 'unknown',
        label: '未知（随实际命中的候选模型决定）',
        badgeText: '费用未知',
        badgeKind: 'unknown',
        isUnknown: true,
        basis: `智能路由未声明固定费用类型，实际计费取决于命中的候选模型${tierNote}`,
      };
    }

    return {
      type: 'unknown',
      label: '未知（缺失费用信息）',
      badgeText: '费用未知',
      badgeKind: 'unknown',
      isUnknown: true,
      basis: `模型元数据缺失费用标签或计费类型${tierNote}`,
    };
  }

  function resolveLastTested(model, allModels) {
    const h = (model && typeof model.health === 'object' && model.health) || null;
    const checkedAt = h ? formatTimestamp(h.checked_at) : '';
    const status = String((h && h.status) || '').trim().toLowerCase();
    const message = String((h && h.message) || '').trim();

    if (checkedAt) {
      const statusMap = {
        passed: { label: '样本通过', kind: 'passed' },
        failed: { label: '测试失败', kind: 'failed' },
        partial: { label: '部分异常', kind: 'partial' },
        stale: { label: '需复测', kind: 'stale' },
      };
      const meta = statusMap[status] || { label: (h && h.label) || '已记录', kind: 'unknown' };
      return {
        text: checkedAt,
        status: status || 'recorded',
        statusLabel: meta.label,
        badgeKind: meta.kind,
        isUnknown: false,
        checkedAt,
        message,
        basis: message || '来自本地模型健康账本（model-health.json）',
      };
    }

    if (status === 'untested') {
      return {
        text: '未测试',
        status: 'untested',
        statusLabel: '未测试',
        badgeKind: 'unknown',
        isUnknown: true,
        checkedAt: '',
        message,
        basis: message || '模型目录可见不代表生成可用，暂无测试时间记录',
      };
    }

    if (model && model.is_alias) {
      let latestTarget = null;
      if (Array.isArray(model.targets) && Array.isArray(allModels)) {
        for (const tId of model.targets) {
          const found = allModels.find((x) => x && (x.id === tId || `${x.gateway}/${x.id}` === tId));
          const tsRaw = found && found.health && found.health.checked_at;
          if (!tsRaw) continue;
          const tMs = new Date(tsRaw).getTime();
          if (!Number.isNaN(tMs) && (!latestTarget || tMs > latestTarget.ms)) {
            latestTarget = { ms: tMs, id: found.id, formatted: formatTimestamp(tsRaw) };
          }
        }
      }
      const extraBasis = latestTarget
        ? `最近候选实测：${latestTarget.formatted}（${latestTarget.id}）`
        : '候选模型暂无近期测试时间记录';
      return {
        text: '未单独测试（按候选模型健康度路由）',
        status: 'alias',
        statusLabel: '按候选路由',
        badgeKind: 'unknown',
        isUnknown: true,
        checkedAt: '',
        message: '',
        basis: extraBasis,
      };
    }

    return {
      text: '未知',
      status: 'unknown',
      statusLabel: '未知',
      badgeKind: 'unknown',
      isUnknown: true,
      checkedAt: '',
      message,
      basis: '暂无测试时间记录（模型目录可见不代表生成可用）',
    };
  }

  function buildSupportedParamsList(model) {
    const sp = (model && typeof model.supported_params === 'object' && model.supported_params) || {};
    const items = [];
    const endpoint = resolveEndpoint(model);
    items.push({ key: 'endpoint', label: '调用端点', value: endpoint });

    const ratios = cleanStringList(sp.aspect_ratios);
    if (ratios.length > 0) {
      items.push({ key: 'aspect_ratio', label: '画幅比例', value: ratios.join(' / ') });
    } else if (sp.aspect_ratio === true) {
      items.push({ key: 'aspect_ratio', label: '画幅比例', value: '支持自定义（如 16:9 / 1:1）' });
    }

    const durations = cleanStringList(sp.durations);
    if (durations.length > 0) {
      items.push({ key: 'duration', label: '时长', value: durations.map((d) => `${d}s`).join(' / ') });
    } else if (sp.duration === true) {
      items.push({ key: 'duration', label: '时长', value: '支持自定义秒数' });
    }

    const minImgs = toFiniteInt(sp.min_images);
    const maxImgs = toFiniteInt(sp.max_images);
    if (sp.images === true && (maxImgs === null || maxImgs === 0)) {
      items.push({ key: 'images', label: '参考图', value: '必填/支持输入图片' });
    } else if (maxImgs !== null && maxImgs > 0) {
      items.push({ key: 'images', label: '参考图', value: `${minImgs ?? 0}~${maxImgs} 张` });
    }

    if (sp.supports_first_last_frame) {
      items.push({ key: 'first_frame / last_frame', label: '首尾帧', value: '支持' });
    }
    if (sp.requires_video_id || (model && model.requires_video_id)) {
      items.push({ key: 'video_media_id', label: '源视频 ID', value: '必填（续写延长）' });
    }
    if (sp.source_videos === true || sp.supports_source_video === true) {
      items.push({
        key: 'source_videos',
        label: '源视频',
        value: sp.source_videos === true ? '必填' : '可选（视频编辑）',
      });
    }
    if (sp.reference_audio === true) {
      items.push({ key: 'reference_audio', label: '参考音频', value: '必填（URL/data URL）' });
    }
    if (sp.reference_text === true) {
      items.push({ key: 'reference_text', label: '参考文本', value: '可选（与参考音频对应）' });
    }
    if (Array.isArray(sp.resolution) && sp.resolution.length > 0) {
      items.push({ key: 'resolution', label: '分辨率', value: cleanStringList(sp.resolution).join(' / ') });
    } else if (sp.supports_resolution) {
      items.push({ key: 'resolution', label: '分辨率', value: '支持传递（由上游决定）' });
    }
    if (sp.supports_negative_prompt || sp.negative_prompt === true) {
      items.push({ key: 'negative_prompt', label: '负向提示词', value: '支持' });
    }
    if (sp.supports_n) {
      items.push({ key: 'n', label: '生成数量', value: '1~4' });
    }
    if (sp.supports_voice || sp.voice === true) {
      items.push({ key: 'voice', label: '音色', value: '支持指定声线' });
    }
    if (sp.speed === true) {
      items.push({ key: 'speed', label: '语速', value: '支持（0.5~2.0）' });
    }
    if (sp.lyrics === true) {
      items.push({ key: 'lyrics', label: '歌词', value: '支持' });
    }
    if (sp.lora === true) {
      items.push({ key: 'lora', label: 'LoRA', value: '支持 HuggingFace LoRA' });
    }
    if (Array.isArray(sp.fps) && sp.fps.length > 0) {
      items.push({ key: 'fps', label: '帧率', value: sp.fps.join(' / ') });
    }
    if (sp.width === true) {
      items.push({ key: 'width', label: '输出宽度', value: '支持自定义像素' });
    }
    if (sp.boomerang === true) {
      items.push({ key: 'boomerang', label: '回弹循环', value: '支持 true/false' });
    }
    if (sp.language === true) {
      items.push({ key: 'language', label: '识别语言', value: '可选（如 zh / en）' });
    }
    if (sp.supports_temperature) {
      items.push({ key: 'temperature', label: '采样温度', value: '0~2' });
    }
    if (Array.isArray(sp.gpu) && sp.gpu.length > 0) {
      items.push({ key: 'gpu', label: '加速器', value: cleanStringList(sp.gpu).join(' / ') });
    }
    if (sp.upscale === true) {
      items.push({ key: 'upscale', label: '2x 超分', value: '支持 true/false' });
    }
    if (sp.high_mem === true) {
      items.push({ key: 'high_mem', label: '大显存模式', value: '支持（A100）' });
    }
    return items;
  }

  function extractModelDetails(model, allModels) {
    const m = model || {};
    const sp = (typeof m.supported_params === 'object' && m.supported_params) || {};
    const hasSp = Object.keys(sp).length > 0;
    const paramNote = String(sp.parameter_note || m.parameter_note || '').trim();
    return {
      id: String(m.id || ''),
      gateway: String(m.gateway || ''),
      gatewayName: String(m.gateway_name || m.gateway || ''),
      category: String(m.category || ''),
      subCategoryLabel: String(m.sub_category_label || ''),
      tier: String(m.tier || ''),
      isAlias: Boolean(m.is_alias),
      useCase: resolveUseCase(m),
      refImages: resolveRefImages(m),
      duration: resolveDuration(m),
      cost: resolveCost(m),
      lastTested: resolveLastTested(m, allModels),
      supportedParamsList: buildSupportedParamsList(m),
      parameterNote: paramNote,
      hasSupportedParams: hasSp,
    };
  }

  function defaultPromptFor(model, endpoint) {
    const cat = String((model && model.category) || '').toLowerCase();
    if (endpoint === '/v1/audio/speech') return '你好，这是一段语音合成示例。';
    if (cat === 'image') return '一只在雨夜咖啡馆窗边打盹的橘猫，暖色电影光影';
    if (cat === 'video') return '日落海面航拍镜头缓缓推进，金色波光闪烁，电影级质感';
    if (cat === 'music') return 'calm rainy night lo-fi jazz piano and soft drums, instrumental';
    if (cat === 'audio') return '你好，欢迎使用 PrismGate 聚合网关语音示例。';
    return '请用一句话介绍你的能力。';
  }

  function escapeSingleQuoteShell(str) {
    return String(str).replace(/'/g, "'\\''");
  }

  function buildModelExample(model, gatewayCtx, maskFn) {
    const m = model || {};
    const sp = (typeof m.supported_params === 'object' && m.supported_params) || {};
    const modelId = String(m.id || '').trim() || 'auto/chat-best';
    const endpoint = resolveEndpoint(m);
    const gw = gatewayCtx && typeof gatewayCtx === 'object' ? gatewayCtx : {};
    const ready = Boolean(gw.ready);
    const rawBase = String(gw.baseUrl || DEFAULT_BASE_URL).trim().replace(/\/+$/, '');
    const apiBase = rawBase.endsWith('/v1') ? rawBase.slice(0, -3) : rawBase;
    const fullUrl = `${apiBase}${endpoint}`;
    const realKey = ready ? String(gw.apiKey || '').trim() : '';
    const mask = typeof maskFn === 'function' ? maskFn : defaultMaskApiKey;
    const displayKey = realKey ? mask(realKey) : PLACEHOLDER_KEY;
    const copyKey = realKey || PLACEHOLDER_KEY;

    const isAsyncTask =
      endpoint === '/v1/images/tasks' ||
      endpoint === '/v1/videos' ||
      endpoint === '/v1/audio/tasks';
    const pollPath = isAsyncTask ? `${endpoint}/<任务id>` : '';

    // 1. 音频转写（multipart/form-data）
    if (endpoint === '/v1/audio/transcriptions') {
      const formFields = {
        model: modelId,
        file: '@sample.wav',
      };
      if (sp.language === true) {
        formFields.language = 'zh';
      }
      if (Array.isArray(sp.gpu) && sp.gpu.length > 0) {
        formFields.gpu = String(sp.gpu[0]);
      }
      const makeCurl = (keyVal) => {
        const lines = [
          `curl -X POST ${fullUrl} \\`,
          `  -H "Authorization: Bearer ${keyVal}" \\`,
          `  -F "file=@sample.wav" \\`,
          `  -F "model=${modelId}"`,
        ];
        if (sp.language === true) {
          lines[lines.length - 1] += ' \\';
          lines.push('  -F "language=zh"');
        }
        return lines.join('\n');
      };
      return {
        endpoint,
        method: 'POST',
        isAsyncTask: false,
        pollPath: '',
        contentType: 'multipart/form-data',
        payload: formFields,
        jsonText: JSON.stringify(formFields, null, 2),
        curlDisplay: makeCurl(displayKey),
        curlCopy: makeCurl(copyKey),
        usedRealKeyOnCopy: Boolean(realKey),
        paramBasisNote: '音频转写端点采用 multipart/form-data 上传音频文件。',
      };
    }

    // 2. OpenAI 语音合成（POST /v1/audio/speech）
    if (endpoint === '/v1/audio/speech') {
      const payload = {
        model: modelId,
        input: defaultPromptFor(m, endpoint),
      };
      if (sp.voice === true || sp.supports_voice === true) {
        payload.voice = modelId.includes('kokoro') ? 'zf_xiaobei' : 'alloy';
      }
      if (sp.speed === true) {
        payload.speed = 1.0;
      }
      if (sp.reference_audio === true) {
        payload.reference_audio = 'https://example.com/ref-voice.wav';
      }
      if (sp.reference_text === true) {
        payload.reference_text = '参考音频对应的原文内容';
      }
      if (Array.isArray(sp.gpu) && sp.gpu.length > 0) {
        payload.gpu = String(sp.gpu[0]);
      }
      const jsonText = JSON.stringify(payload, null, 2);
      const makeCurl = (keyVal) =>
        `curl -X POST ${fullUrl} \\\n` +
        `  -H "Authorization: Bearer ${keyVal}" \\\n` +
        `  -H "Content-Type: application/json" \\\n` +
        `  -d '${escapeSingleQuoteShell(jsonText)}' \\\n` +
        `  --output speech.wav`;
      return {
        endpoint,
        method: 'POST',
        isAsyncTask: false,
        pollPath: '',
        contentType: 'application/json',
        payload,
        jsonText,
        curlDisplay: makeCurl(displayKey),
        curlCopy: makeCurl(copyKey),
        usedRealKeyOnCopy: Boolean(realKey),
        paramBasisNote: '基于 supported_params 生成 /v1/audio/speech 请求体，返回二进制音频流。',
      };
    }

    // 3. 文本 / 多模态对话（POST /v1/chat/completions）
    if (endpoint === '/v1/chat/completions') {
      const payload = {
        model: modelId,
        messages: [{ role: 'user', content: defaultPromptFor(m, endpoint) }],
      };
      if (sp.supports_temperature === true) {
        payload.temperature = 0.7;
      }
      const jsonText = JSON.stringify(payload, null, 2);
      const makeCurl = (keyVal) =>
        `curl -X POST ${fullUrl} \\\n` +
        `  -H "Authorization: Bearer ${keyVal}" \\\n` +
        `  -H "Content-Type: application/json" \\\n` +
        `  -d '${escapeSingleQuoteShell(jsonText)}'`;
      return {
        endpoint,
        method: 'POST',
        isAsyncTask: false,
        pollPath: '',
        contentType: 'application/json',
        payload,
        jsonText,
        curlDisplay: makeCurl(displayKey),
        curlCopy: makeCurl(copyKey),
        usedRealKeyOnCopy: Boolean(realKey),
        paramBasisNote: Object.keys(sp).length > 0
          ? '基于 supported_params 生成 OpenAI Chat 请求示例。'
          : '智能路由未声明固定 supported_params，示例采用标准 OpenAI Chat 格式。',
      };
    }

    // 4. 异步媒体任务（/v1/images/tasks、/v1/videos、/v1/audio/tasks）
    const payload = {
      model: modelId,
      prompt: defaultPromptFor(m, endpoint),
    };

    const minImgs = toFiniteInt(sp.min_images !== undefined ? sp.min_images : m.min_images) ?? 0;
    const maxImgs = toFiniteInt(sp.max_images !== undefined ? sp.max_images : m.max_images) ?? 0;
    if (minImgs > 0) {
      const imgs = [];
      for (let i = 1; i <= minImgs; i += 1) {
        imgs.push(`https://example.com/ref-${i}.png`);
      }
      payload.images = imgs;
    } else if (sp.images === true) {
      payload.images = ['https://example.com/input.png'];
    }

    if (sp.requires_video_id === true || m.requires_video_id === true) {
      payload.video_media_id = '<上一次视频任务返回的 video_media_id>';
    }
    if (sp.source_videos === true) {
      payload.source_videos = ['https://example.com/input.mp4'];
    }
    if (sp.reference_audio === true) {
      payload.reference_audio = 'https://example.com/ref-audio.wav';
    }

    const ratios = cleanStringList(sp.aspect_ratios);
    if (ratios.length > 0) {
      payload.aspect_ratio = ratios[0];
    } else if (sp.aspect_ratio === true) {
      payload.aspect_ratio = '16:9';
    }

    const durations = cleanStringList(sp.durations);
    if (durations.length > 0) {
      const defDur = String(sp.default_duration || '').trim();
      payload.duration = defDur && durations.includes(defDur) ? defDur : durations[0];
    } else if (sp.duration === true) {
      payload.duration = modelId.includes('acestep') ? '30' : '5';
    }

    if (Array.isArray(sp.resolution) && sp.resolution.length > 0) {
      payload.resolution = String(sp.resolution[0]);
    } else if (sp.supports_resolution === true) {
      payload.resolution = '1080p';
    }

    if (sp.supports_negative_prompt === true || sp.negative_prompt === true) {
      payload.negative_prompt = 'blurry, watermark';
    }
    if (sp.supports_n === true) {
      payload.n = 1;
    }
    if (sp.supports_voice === true || sp.voice === true) {
      payload.voice = modelId.includes('vids') ? 'Puck' : 'alloy';
    }
    if (sp.lyrics === true) {
      payload.lyrics = '[verse]\n海风吹过金色沙滩';
    }
    if (Array.isArray(sp.fps) && sp.fps.length > 0) {
      payload.fps = sp.fps[0];
    }
    if (sp.width === true) {
      payload.width = 480;
    }
    if (sp.boomerang === true) {
      payload.boomerang = false;
    }
    if (sp.upscale === true) {
      payload.upscale = true;
    }
    if (Array.isArray(sp.gpu) && sp.gpu.length > 0) {
      payload.gpu = String(sp.gpu[0]);
    }

    const jsonText = JSON.stringify(payload, null, 2);
    const makeCurl = (keyVal) =>
      `# 1. 提交异步任务\n` +
      `curl -X POST ${fullUrl} \\\n` +
      `  -H "Authorization: Bearer ${keyVal}" \\\n` +
      `  -H "Content-Type: application/json" \\\n` +
      `  -d '${escapeSingleQuoteShell(jsonText)}'\n\n` +
      `# 2. 轮询任务结果（与 BeefTV 插件协议一致）\n` +
      `curl ${apiBase}${pollPath} \\\n` +
      `  -H "Authorization: Bearer ${keyVal}"`;

    const hasExplicitParams = Object.keys(sp).length > 0;
    const refHint = maxImgs > 0 && minImgs === 0 && !sp.images
      ? `；可选附加最多 ${maxImgs} 张参考图（images）`
      : '';
    return {
      endpoint,
      method: 'POST',
      isAsyncTask: true,
      pollPath,
      contentType: 'application/json',
      payload,
      jsonText,
      curlDisplay: makeCurl(displayKey),
      curlCopy: makeCurl(copyKey),
      usedRealKeyOnCopy: Boolean(realKey),
      paramBasisNote: hasExplicitParams
        ? `依据 supported_params 动态生成，参数字段与 BeefTV 插件保持一致${refHint}。`
        : `该路由未声明固定 supported_params，示例采用 ${endpoint} 通用字段${refHint}。`,
    };
  }

  function tierBadgeClass(tier, isAlias) {
    if (isAlias) return 'md-tier-alias';
    const t = String(tier || '').toUpperCase();
    if (t === 'S') return 'md-tier-s';
    if (t === 'A') return 'md-tier-a';
    if (t === 'B') return 'md-tier-b';
    return 'md-tier-legacy';
  }

  function renderDetailPanelHtml(model, details, example, mode) {
    const activeMode = mode === 'json' ? 'json' : 'curl';
    const codeText = activeMode === 'json' ? example.jsonText : example.curlDisplay;
    const jsonLabel = example.contentType === 'multipart/form-data' ? '表单字段' : 'JSON 参数';

    const targetsHtml = details.useCase.targets && details.useCase.targets.length
      ? `<div class="md-fact-basis">候选链：<code class="md-targets-code">${escapeHtml(details.useCase.targets.join(' → '))}</code></div>`
      : '';

    const paramsHtml = details.supportedParamsList.length > 0
      ? details.supportedParamsList
          .map((p) => `<span class="md-param-chip"><code>${escapeHtml(p.key)}</code><span>${escapeHtml(p.label)}：${escapeHtml(p.value)}</span></span>`)
          .join('')
      : '<span class="md-param-note">未声明固定 supported_params（按基础端点格式调用）。</span>';

    const paramNoteHtml = details.parameterNote
      ? `<div class="md-param-note">实测与适配说明：${escapeHtml(details.parameterNote)}</div>`
      : '';

    const copyBtnLabel = activeMode === 'json' ? `复制 ${jsonLabel}` : '复制 curl';
    const copyHint = activeMode === 'curl'
      ? (example.usedRealKeyOnCopy
          ? '页面已隐藏真实 API Key；点击「复制 curl」会复制含真实 Key 的可执行命令。'
          : '网关配置未就绪或免鉴权，curl 使用占位符 <YOUR_API_KEY>，不会复制旧缓存密钥。')
      : example.paramBasisNote;

    return `
      <div class="md-facts-grid">
        <div class="md-fact-card is-full">
          <div class="md-fact-label"><span>用途</span></div>
          <div class="md-fact-value ${details.useCase.isUnknown ? 'is-unknown' : ''}" data-md-field="use_case">${escapeHtml(details.useCase.text)}</div>
          ${targetsHtml}
          <div class="md-fact-basis">依据：${escapeHtml(details.useCase.basis)}</div>
        </div>
        <div class="md-fact-card">
          <div class="md-fact-label"><span>参考图限制</span></div>
          <div class="md-fact-value ${details.refImages.isUnknown ? 'is-unknown' : ''}" data-md-field="ref_images">${escapeHtml(details.refImages.text)}</div>
          <div class="md-fact-basis">${escapeHtml(details.refImages.basis)}</div>
        </div>
        <div class="md-fact-card">
          <div class="md-fact-label"><span>时长</span></div>
          <div class="md-fact-value ${details.duration.isUnknown ? 'is-unknown' : ''}" data-md-field="duration">${escapeHtml(details.duration.text)}</div>
          <div class="md-fact-basis">${escapeHtml(details.duration.basis)}</div>
        </div>
        <div class="md-fact-card">
          <div class="md-fact-label">
            <span>费用类型</span>
            <span class="md-pill md-cost-${escapeHtml(details.cost.badgeKind)}">${escapeHtml(details.cost.badgeText)}</span>
          </div>
          <div class="md-fact-value ${details.cost.isUnknown ? 'is-unknown' : ''}" data-md-field="cost">${escapeHtml(details.cost.label)}</div>
          <div class="md-fact-basis">${escapeHtml(details.cost.basis)}</div>
        </div>
        <div class="md-fact-card">
          <div class="md-fact-label">
            <span>最近测试时间</span>
            <span class="md-pill md-health-${escapeHtml(details.lastTested.badgeKind)}">${escapeHtml(details.lastTested.statusLabel)}</span>
          </div>
          <div class="md-fact-value ${details.lastTested.isUnknown ? 'is-unknown' : ''}" data-md-field="last_tested">${escapeHtml(details.lastTested.text)}</div>
          <div class="md-fact-basis">${escapeHtml(details.lastTested.basis)}</div>
        </div>
      </div>

      <div class="md-section">
        <div class="md-section-title">
          <span>支持参数（supported_params）</span>
        </div>
        <div class="md-params-list">${paramsHtml}</div>
        ${paramNoteHtml}
      </div>

      <div class="md-section">
        <div class="md-example-box">
          <div class="md-example-head">
            <div class="md-example-tabs" role="tablist" aria-label="调用示例格式">
              <button class="md-example-tab ${activeMode === 'curl' ? 'active' : ''}" type="button" role="tab" aria-selected="${activeMode === 'curl' ? 'true' : 'false'}" data-md-action="switch-example" data-model-id="${escapeHtml(model.id)}" data-example-mode="curl">curl 命令</button>
              <button class="md-example-tab ${activeMode === 'json' ? 'active' : ''}" type="button" role="tab" aria-selected="${activeMode === 'json' ? 'true' : 'false'}" data-md-action="switch-example" data-model-id="${escapeHtml(model.id)}" data-example-mode="json">${escapeHtml(jsonLabel)}</button>
            </div>
            <div class="md-example-actions">
              <span class="md-endpoint-badge">${escapeHtml(example.method)} ${escapeHtml(example.endpoint)}</span>
              <button class="md-btn" type="button" data-md-action="copy-example" data-model-id="${escapeHtml(model.id)}" data-example-mode="${escapeHtml(activeMode)}">${escapeHtml(copyBtnLabel)}</button>
            </div>
          </div>
          <pre class="md-example-pre" data-md-example-code>${escapeHtml(codeText)}</pre>
          <div class="md-example-hint">${escapeHtml(copyHint)}</div>
        </div>
      </div>
    `;
  }

  function renderCardHtml(model, ctx, idx) {
    const details = extractModelDetails(model, ctx.allModels);
    const expanded = expandedIds.has(model.id);
    const exampleMode = exampleModeById.get(model.id) || 'curl';
    const panelId = `mdDetailPanel_${idx}`;
    const tierText = model.is_alias ? '智能路由' : (model.tier || 'A');
    const tierCls = tierBadgeClass(model.tier, model.is_alias);
    const tags = Array.isArray(model.tags) ? model.tags : [];
    const tagsHtml = tags.length > 0
      ? `<div class="md-tags-row">${tags.map((tg) => `<span class="md-tag">${escapeHtml(tg)}</span>`).join('')}</div>`
      : '';

    const detailInner = expanded
      ? renderDetailPanelHtml(model, details, buildModelExample(model, ctx.gateway, ctx.maskApiKey), exampleMode)
      : '';

    return `
      <article class="md-card ${expanded ? 'is-expanded' : ''}" data-model-id="${escapeHtml(model.id)}">
        <div class="md-card-head">
          <div class="md-card-ident">
            <code class="md-model-id">${escapeHtml(model.id)}</code>
            <span class="md-pill ${tierCls}">${escapeHtml(tierText)}</span>
            <span class="md-gateway-name">${escapeHtml(details.gatewayName)}</span>
            <span class="md-pill md-cost-${escapeHtml(details.cost.badgeKind)}" data-md-cost-badge>${escapeHtml(details.cost.badgeText)}</span>
            <span class="md-pill md-health-${escapeHtml(details.lastTested.badgeKind)}" data-md-health-badge>${escapeHtml(details.lastTested.statusLabel)}</span>
          </div>
          <div class="md-card-actions">
            <button class="md-btn ${expanded ? 'is-active' : ''}" type="button" data-md-action="toggle-detail" data-model-id="${escapeHtml(model.id)}" aria-expanded="${expanded ? 'true' : 'false'}" aria-controls="${panelId}">${expanded ? '收起详情' : '详情 & 示例'}</button>
            <button class="md-btn" type="button" data-md-action="copy-id" data-model-id="${escapeHtml(model.id)}">复制 ID</button>
          </div>
        </div>
        <div class="md-usecase-line ${details.useCase.isUnknown ? 'is-unknown' : ''}">${escapeHtml(details.useCase.text)}</div>
        <div class="md-summary-strip">
          <span class="md-summary-item ${details.refImages.isUnknown ? 'is-unknown' : ''}">参考图：<strong>${escapeHtml(details.refImages.text)}</strong></span>
          <span class="md-summary-item ${details.duration.isUnknown ? 'is-unknown' : ''}">时长：<strong>${escapeHtml(details.duration.text)}</strong></span>
          <span class="md-summary-item ${details.lastTested.isUnknown ? 'is-unknown' : ''}">最近测试：<strong>${escapeHtml(details.lastTested.text)}</strong></span>
        </div>
        ${tagsHtml}
        <div class="md-detail-panel" id="${panelId}" ${expanded ? '' : 'hidden'}>${detailInner}</div>
      </article>
    `;
  }

  async function writeClipboard(text, okMsg, ctx) {
    const notify = typeof ctx.toast === 'function' ? ctx.toast : () => {};
    try {
      if (global.navigator && global.navigator.clipboard && typeof global.navigator.clipboard.writeText === 'function') {
        await global.navigator.clipboard.writeText(String(text));
        notify(okMsg, true);
        return true;
      }
      notify('当前环境不支持剪贴板写入，请手动选中复制', false);
      return false;
    } catch (_err) {
      notify('复制失败，请手动选中复制', false);
      return false;
    }
  }

  function restoreFocus(container, action, modelId, exampleMode) {
    if (!container || typeof container.querySelectorAll !== 'function') return;
    const buttons = container.querySelectorAll('button[data-md-action]');
    for (const btn of buttons) {
      if (!btn || !btn.dataset) continue;
      if (btn.dataset.mdAction !== action || btn.dataset.modelId !== modelId) continue;
      if (exampleMode && btn.dataset.exampleMode !== exampleMode) continue;
      if (typeof btn.focus === 'function') {
        btn.focus();
      }
      return;
    }
  }

  function handleContainerClick(container, event) {
    const ctx = containerContextMap.get(container);
    if (!ctx) return;
    let target = event && event.target;
    while (target && target !== container && !(target.dataset && target.dataset.mdAction)) {
      target = target.parentElement || target.parentNode;
    }
    if (!target || !target.dataset || !target.dataset.mdAction) return;

    const action = target.dataset.mdAction;
    const modelId = target.dataset.modelId || '';
    const model = ctx.modelById.get(modelId);

    if (action === 'copy-id') {
      if (typeof ctx.copyModelId === 'function') {
        ctx.copyModelId(modelId);
      } else {
        writeClipboard(modelId, `已复制模型 ID：${modelId}`, ctx);
      }
      return;
    }

    if (!model) return;

    if (action === 'toggle-detail') {
      if (expandedIds.has(modelId)) {
        expandedIds.delete(modelId);
      } else {
        expandedIds.add(modelId);
      }
      renderModels(container, ctx.models, ctx.options);
      restoreFocus(container, 'toggle-detail', modelId, '');
      return;
    }

    if (action === 'switch-example') {
      const nextMode = target.dataset.exampleMode === 'json' ? 'json' : 'curl';
      exampleModeById.set(modelId, nextMode);
      expandedIds.add(modelId);
      renderModels(container, ctx.models, ctx.options);
      restoreFocus(container, 'switch-example', modelId, nextMode);
      return;
    }

    if (action === 'copy-example') {
      const mode = target.dataset.exampleMode === 'json' ? 'json' : 'curl';
      const example = buildModelExample(model, ctx.gateway, ctx.maskApiKey);
      if (mode === 'json') {
        const label = example.contentType === 'multipart/form-data' ? '表单字段' : 'JSON 参数';
        writeClipboard(example.jsonText, `已复制 ${modelId} 的${label}`, ctx);
      } else {
        const msg = example.usedRealKeyOnCopy
          ? `已复制 ${modelId} 的 curl 命令（含真实 API Key）`
          : `已复制 ${modelId} 的 curl 命令（含占位符，请替换 API Key）`;
        writeClipboard(example.curlCopy, msg, ctx);
      }
    }
  }

  function bindContainerOnce(container) {
    if (!container || boundContainers.has(container) || typeof container.addEventListener !== 'function') {
      return;
    }
    boundContainers.add(container);
    container.addEventListener('click', (event) => handleContainerClick(container, event));
  }

  function renderModels(container, models, options) {
    if (!container) return;
    const opts = options && typeof options === 'object' ? options : {};
    const list = Array.isArray(models) ? models : [];
    const catLabels = Object.assign({}, DEFAULT_CAT_LABELS, opts.catLabels || {});
    const allModels = Array.isArray(opts.allModels) ? opts.allModels : list;
    const gateway = opts.gateway && typeof opts.gateway === 'object' ? opts.gateway : { ready: false };
    const maskApiKey = typeof opts.maskApiKey === 'function' ? opts.maskApiKey : defaultMaskApiKey;

    const modelById = new Map();
    for (const m of list) {
      if (m && m.id) modelById.set(String(m.id), m);
    }

    const ctx = {
      models: list,
      allModels,
      modelById,
      gateway,
      maskApiKey,
      toast: opts.toast,
      copyModelId: opts.copyModelId,
      options: opts,
    };
    containerContextMap.set(container, ctx);
    bindContainerOnce(container);

    if (list.length === 0) {
      container.innerHTML = '<div class="v1-model-empty">没有匹配的模型（可取消勾选「仅看主力推荐」查看全部）</div>';
      return;
    }

    const groups = new Map();
    for (const m of list) {
      const gKey = m.is_alias
        ? '0_alias'
        : `${m.category || 'other'}::${m.sub_category_label || catLabels[m.category] || '其他'}`;
      const gTitle = m.is_alias
        ? '⚡ 智能场景路由（推荐接入方直接填，自动选最强 + 容灾切换）'
        : `${catLabels[m.category] || m.category || '其他'} · ${m.sub_category_label || '通用'}`;
      if (!groups.has(gKey)) groups.set(gKey, { title: gTitle, items: [] });
      groups.get(gKey).items.push(m);
    }

    let cardIdx = 0;
    const htmlParts = [];
    for (const [, grp] of groups) {
      grp.items.sort((a, b) => (a.tier_rank ?? 9) - (b.tier_rank ?? 9));
      const rowsHtml = grp.items.map((m) => renderCardHtml(m, ctx, cardIdx++)).join('');
      htmlParts.push(`
        <section class="md-group">
          <div class="md-group-head">${escapeHtml(grp.title)} <span class="md-group-count">(${grp.items.length})</span></div>
          ${rowsHtml}
        </section>
      `);
    }
    container.innerHTML = htmlParts.join('');
  }

  function resetExpanded() {
    expandedIds.clear();
    exampleModeById.clear();
  }

  function resetSensitiveState() {
    // 模块不在 DOM 中保留明文密钥；切页/关闭时同步清空展开态即可。
    resetExpanded();
  }

  global.PrismGateModelDetails = {
    extractModelDetails,
    buildModelExample,
    renderModels,
    resetExpanded,
    resetSensitiveState,
    formatTimestamp,
    resolveEndpoint,
    handleContainerClick,
  };
})(typeof window !== 'undefined' ? window : globalThis);

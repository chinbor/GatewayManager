"""模型测试结果与动态生命周期账本：区分永久下架、订阅权限受限与临时波动短熔断。"""
import json
import os
import re
import threading
import time
from datetime import datetime, timezone

LOCK = threading.Lock()
PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'model-health.json')
LIFECYCLE_PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'model-lifecycle.json')

# 确认废弃/下架后的自动复探间隔（默认 7 天）
REPROBE_INTERVAL_SEC = 7 * 86400
# 临时波动短熔断时长（首次 3 分钟，连续失败 5 分钟）
CIRCUIT_BASE_SEC = 180.0
CIRCUIT_MAX_SEC = 300.0

_CIRCUIT_LOCK = threading.Lock()
# (service, model) -> {"until": monotonic_ts, "streak": int, "reason": str, "opened_at": wall_ts}
_CIRCUIT_BREAKERS: dict[tuple[str, str], dict] = {}

_DEPRECATED_PATTERNS = (
    'deprecated_model_key',
    'model_deprecated',
    'unknown_model_key',
    'model_not_found',
    'no such model',
    'does not exist',
    'is not found',
    'unsupported model',
    'not supported for generatecontent',
    'model is deprecated',
    'has been deprecated',
)

_REQUIRES_PRO_PATTERNS = (
    'public_error_model_access_denied',
    'model_access_denied',
    'requires entitlement',
    'subscription required',
    'insufficient tier',
    '需要 plus 账号',
    '需要 pro 账号',
    '需要 ultra 账号',
    '账号等级不足',
)

_CLIENT_POLICY_PATTERNS = (
    'content_policy',
    'policy_violation',
    'unsafe_generation',
    'public_error_unsafe',
    'prohibited_content',
    'prominent_people',
    'safety filter',
    'blocked by safety',
    '内容审核',
    '内容安全',
    '策略拒绝',
)

_TRANSIENT_PATTERNS = (
    'rate limit',
    'resource_exhausted',
    'too many requests',
    'quota',
    'timed out',
    'timeout',
    'temporarily unavailable',
    'overloaded',
    'captcha',
    'connection refused',
    'connection reset',
    'bad gateway',
    'service unavailable',
    'gateway timeout',
    '超时',
    '排队',
    '限流',
    '忙碌',
)


def classify_error(status: int, error_text: str) -> str:
    """将上游错误分类为 deprecated / requires_pro / transient / other。"""
    low = (error_text or '').lower()
    if status == 410:
        return 'deprecated'
    if any(p in low for p in _DEPRECATED_PATTERNS):
        return 'deprecated'
    if status == 404 and any(k in low for k in ('model', 'not found', 'unknown', 'unsupported')):
        return 'deprecated'
    if status == 400 and any(p in low for p in _CLIENT_POLICY_PATTERNS):
        return 'other'
    if any(p in low for p in _REQUIRES_PRO_PATTERNS):
        return 'requires_pro'
    if status == 403 and any(k in low for k in ('access', 'denied', 'permission', 'entitlement', 'tier', 'subscription', 'forbidden')):
        return 'requires_pro'
    if status in (429, 500, 502, 503, 504) or any(p in low for p in _TRANSIENT_PATTERNS):
        return 'transient'
    if re.search(r'\b(429|502|503|504)\b', low):
        return 'transient'
    return 'other'


def _read_lifecycle_locked() -> dict:
    try:
        with open(LIFECYCLE_PATH, encoding='utf-8') as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_lifecycle_locked(data: dict) -> None:
    tmp = LIFECYCLE_PATH + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, LIFECYCLE_PATH)


def read_lifecycle() -> dict:
    with LOCK:
        return _read_lifecycle_locked()


def is_circuit_open(service: str, model: str) -> bool:
    key = (str(service or '').strip().lower(), str(model or '').strip().lower())
    now = time.monotonic()
    with _CIRCUIT_LOCK:
        entry = _CIRCUIT_BREAKERS.get(key)
        if not entry:
            return False
        if entry['until'] <= now:
            _CIRCUIT_BREAKERS.pop(key, None)
            return False
        return True


def observe_outcome(service: str, model: str, ok: bool, status: int = 200, error: str = '') -> dict:
    """根据每次真实请求或体检的结果，更新短熔断与持久化生命周期账本。"""
    svc = str(service or '').strip().lower()
    mid = str(model or '').strip()
    if not svc or not mid:
        return {'action': 'noop'}
    ckey = (svc, mid.lower())
    lkey = f'{svc}/{mid}'
    now_wall = time.time()
    now_iso = datetime.now(timezone.utc).isoformat()

    if ok:
        with _CIRCUIT_LOCK:
            _CIRCUIT_BREAKERS.pop(ckey, None)
        with LOCK:
            data = _read_lifecycle_locked()
            cur = data.get(lkey)
            if isinstance(cur, dict) and cur.get('state') == 'auto_disabled':
                data.pop(lkey, None)
                _write_lifecycle_locked(data)
                return {'action': 'recovered'}
        return {'action': 'ok'}

    kind = classify_error(int(status or 0), error or '')
    if kind == 'deprecated':
        with LOCK:
            data = _read_lifecycle_locked()
            data[lkey] = {
                'service': svc,
                'model': mid,
                'state': 'auto_disabled',
                'reason': (error or f'HTTP {status}')[:260],
                'updated_at': now_iso,
                'reprobe_after': now_wall + REPROBE_INTERVAL_SEC,
            }
            _write_lifecycle_locked(data)
        return {'action': 'auto_disabled', 'kind': kind}

    if kind == 'requires_pro':
        with LOCK:
            data = _read_lifecycle_locked()
            prev = data.get(lkey) if isinstance(data.get(lkey), dict) else {}
            # 若已标为 requires_pro 后再次在有 Pro 的池子里触发 ACCESS_DENIED，则升级为 requires_ultra
            next_state = 'requires_ultra' if prev.get('state') in ('requires_pro', 'requires_ultra') else 'requires_pro'
            data[lkey] = {
                'service': svc,
                'model': mid,
                'state': next_state,
                'reason': (error or f'HTTP {status}')[:260],
                'updated_at': now_iso,
            }
            _write_lifecycle_locked(data)
        return {'action': f'marked_{next_state}', 'kind': kind}

    if kind == 'transient':
        now_mono = time.monotonic()
        with _CIRCUIT_LOCK:
            prev = _CIRCUIT_BREAKERS.get(ckey)
            streak = (prev['streak'] + 1) if (prev and prev['until'] > now_mono - 600) else 1
            ttl = CIRCUIT_MAX_SEC if streak >= 2 else CIRCUIT_BASE_SEC
            _CIRCUIT_BREAKERS[ckey] = {
                'until': now_mono + ttl,
                'streak': streak,
                'ttl_sec': ttl,
                'reason': (error or f'HTTP {status}')[:200],
                'opened_at': now_iso,
            }
        return {'action': 'circuit_opened', 'kind': kind, 'ttl_sec': ttl}

    return {'action': 'ignored', 'kind': kind}


def get_lifecycle_snapshot() -> dict:
    """返回当前持久化生命周期状态与活动短熔断列表。"""
    persisted = read_lifecycle()
    now_mono = time.monotonic()
    active_circuits: list[dict] = []
    with _CIRCUIT_LOCK:
        expired = [k for k, v in _CIRCUIT_BREAKERS.items() if v['until'] <= now_mono]
        for k in expired:
            _CIRCUIT_BREAKERS.pop(k, None)
        for (svc, mid), v in _CIRCUIT_BREAKERS.items():
            active_circuits.append({
                'service': svc,
                'model': mid,
                'remaining_sec': max(0, int(v['until'] - now_mono)),
                'streak': v['streak'],
                'reason': v['reason'],
                'opened_at': v['opened_at'],
            })
    return {
        'models': persisted,
        'circuits': active_circuits,
    }


def read():
    with LOCK:
        try:
            with open(PATH, encoding='utf-8') as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}


def record(service, model, payload, result):
    mode = 'reference' if payload.get('images') else 'prompt'
    scope = f"{payload.get('protocol') or 'auto'}:{mode}"
    entry = {
        'status': 'passed' if result.get('ok') else 'failed',
        'checked_at': datetime.now(timezone.utc).isoformat(),
        'scope': scope,
        'message': (result.get('error') or '已取得预期类型响应；未验证全部参数及媒体质量')[:500],
        'elapsed_sec': result.get('elapsed_sec'),
    }
    with LOCK:
        try:
            with open(PATH, encoding='utf-8') as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = {}
        key = f'{service}/{model}'
        data.setdefault(key, {})[scope] = entry
        tmp = PATH + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, PATH)
    try:
        observe_outcome(
            service,
            model,
            bool(result.get('ok')),
            status=int(result.get('status') or (200 if result.get('ok') else 502)),
            error=str(result.get('error') or ''),
        )
    except Exception:
        pass
    return summarize(data[key])


def summarize(scopes):
    entries = list(scopes.values())
    if not entries:
        return {'status': 'untested', 'label': '未测试', 'message': '模型目录可见不代表生成可用'}
    latest = max(entries, key=lambda e: e['checked_at'])
    fresh = [e for e in entries if (datetime.now(timezone.utc) - datetime.fromisoformat(e['checked_at'])).total_seconds() < 86400]
    if not fresh:
        state, label = 'stale', '需复测'
    else:
        states = {e['status'] for e in fresh}
        if states == {'passed'}:
            state, label = 'passed', '样本通过'
        elif states == {'failed'}:
            state, label = 'failed', '测试失败'
        else:
            state, label = 'partial', '部分异常'
    return {'status': state, 'label': label, 'checked_at': latest['checked_at'],
            'message': '；'.join(f"{e['scope']}: {e['message']}" for e in fresh) or latest['message'],
            'scopes': entries}


def validate_result(category, result):
    if not result.get('ok'):
        return result
    # Gemini 网页版音乐模型（如 gemini-music）会以带封面图的 MP4 容器（video/mp4）返回音频，
    # 当 music/audio 分类未提取到纯 audio/* 但已提取到 videos 时，兼容归入 audios。
    if category in ('music', 'audio') and not result.get('audios') and result.get('videos'):
        result['audios'] = list(result['videos'])
    field = {'image': 'images', 'video': 'videos', 'music': 'audios', 'audio': 'audios'}.get(category)
    if field and not result.get(field):
        result.update(ok=False, error=f'接口已响应，但未返回预期的{category}媒体；请检查模型路由与响应内容')
    elif category == 'text' and not (result.get('text') or '').strip():
        result.update(ok=False, error='接口返回空文本，不能判定连通测试通过')
    return result

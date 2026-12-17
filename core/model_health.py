"""模型测试结果账本：只记录实际请求，不把模型目录当成可用性证明。"""
import json
import os
import threading
from datetime import datetime, timezone

LOCK = threading.Lock()
PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'model-health.json')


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

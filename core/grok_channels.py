# -*- coding: utf-8 -*-
"""Grok 渠道开关：默认仅 Web，Build 需用户显式开启后再同步客户端密钥范围。"""
from __future__ import annotations

import json
import os
from typing import Any

from core import config as gm_config
from core import layout
from core.grok_adapter import CHANNEL_PREFIX, _normalize_channel, enabled_channels


def _settings_path() -> str:
    return layout.location(gm_config.APP_DIR, "settings.json")


def _read_settings() -> dict[str, Any]:
    path = _settings_path()
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError, UnicodeError):
        return {}
    return data if isinstance(data, dict) else {}


def current_channels() -> tuple[str, ...]:
    return enabled_channels(_read_settings())


def managed_build_enabled() -> bool:
    data = _read_settings()
    values = data.get("grok_channels")
    if not isinstance(values, (list, tuple)):
        return False
    return "build" in {_normalize_channel(str(part)) for part in values}


def save_channels(channels: list[str] | tuple[str, ...]) -> tuple[str, ...]:
    cleaned = []
    for item in channels:
        channel = _normalize_channel(str(item))
        if channel and channel not in cleaned:
            cleaned.append(channel)
    if "web" not in cleaned:
        cleaned.insert(0, "web")
    path = _settings_path()
    data = _read_settings()
    data["grok_channels"] = cleaned
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    os.replace(tmp, path)
    try:
        import app

        app._SETTINGS["grok_channels"] = list(cleaned)
    except Exception:
        pass
    return tuple(cleaned)


def enable_build() -> dict[str, Any]:
    channels = list(current_channels())
    if "build" not in channels:
        channels.append("build")
    saved = save_channels(channels)
    return {
        "ok": True,
        "channels": [CHANNEL_PREFIX[ch] for ch in saved],
        "build_enabled": "build" in saved,
    }

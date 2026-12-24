import json
import os
import sys
from typing import Any

# 兼容源码运行与 PyInstaller 打包后的便携目录（配置/数据库/gateways 始终落在 exe 同级目录）
if getattr(sys, "frozen", False):
    APP_DIR = os.path.dirname(os.path.abspath(sys.executable))
    BUNDLE_DIR = getattr(sys, "_MEIPASS", APP_DIR)
else:
    APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    BUNDLE_DIR = APP_DIR
WORKSPACE_DIR = APP_DIR
GATEWAYS_DIR = os.path.join(APP_DIR, "gateways")
SERVICES_JSON_PATH = os.path.join(APP_DIR, "config", "services.json")
PROXY_URL = os.environ.get("GM_PROXY_URL", "http://127.0.0.1:7897").strip()


def gateway_path(base_dir: str, name: str, *parts: str) -> str:
    """解析内置网关路径：优先匹配 gateways/<name>，兼容历史 Gateway/<name> 目录结构。"""
    for root in (
        os.path.join(base_dir, "gateways", name),
        os.path.join(base_dir, "GatewayManager", "gateways", name),
        os.path.join(base_dir, "Gateway", name),
    ):
        if os.path.isdir(root):
            return os.path.join(root, *parts)
    return os.path.join(base_dir, "gateways", name, *parts)


def load_services() -> list[dict[str, Any]]:
    with open(SERVICES_JSON_PATH, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, list):
        raise ValueError("services.json must be a JSON array")
    return data

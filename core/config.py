import json
import os
from typing import Any

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKSPACE_DIR = os.path.dirname(APP_DIR)
SERVICES_JSON_PATH = os.path.join(APP_DIR, "services.json")
PROXY_URL = os.environ.get("GM_PROXY_URL", "http://127.0.0.1:7897").strip()


def load_services() -> list[dict[str, Any]]:
    with open(SERVICES_JSON_PATH, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, list):
        raise ValueError("services.json must be a JSON array")
    return data

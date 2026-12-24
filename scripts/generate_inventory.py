#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""离线可复现能力清单生成器与漂移校验器（纯标准库、零网络、零运行态依赖）。

从仓库单一事实源采集：
1. services.json（内置 2API 网关服务，区分 Google 账号托管服务与独立账号服务）
2. core/account_sync.py（Google 账号托管同步目标声明）
3. core/admin_auth.py（本机免密管理反代端口）
4. core/preflight.py（网关入口类型 Go / Python）
5. core/colab_studio.py（COLAB_VIRTUAL_MODELS 虚拟模型注册表）
6. core/v1_gateway.py（AUTO_ALIASES 智能路由别名）
7. mcp_server.py（TOOLS 本机 MCP 工具声明）

用法：
  python scripts/generate_inventory.py                # 重新生成 docs/inventory.md
  python scripts/generate_inventory.py --check        # CI 校验 docs/inventory.md 是否存在漂移
  python scripts/generate_inventory.py --stdout       # 输出 Markdown 到标准输出
  python scripts/generate_inventory.py --json         # 输出结构化 JSON 到标准输出
"""
from __future__ import annotations

import argparse
import ast
import difflib
import json
import os
import sys
from collections import Counter
from typing import Any

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_OUTPUT_REL = os.path.join("docs", "inventory.md")

if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

_FALLBACK_GOOGLE_GATEWAY_IDS: tuple[str, ...] = (
    "aistudio2api",
    "gemini2api",
    "flow2api",
    "flowmusic2api",
    "vids2api",
)
_COMPUTE_TIER_ORDER: tuple[str, ...] = ("CPU", "T4", "L4", "A100")


def _extract_google_gateway_ids(repo_root: str) -> tuple[str, ...]:
    """从 core/account_sync.py 的 gw_defs 静态解析 Google 账号同步目标列表（不执行运行时逻辑）。"""
    sync_path = os.path.join(repo_root, "core", "account_sync.py")
    if not os.path.isfile(sync_path):
        return _FALLBACK_GOOGLE_GATEWAY_IDS
    try:
        with open(sync_path, "r", encoding="utf-8") as f:
            tree = ast.parse(f.read(), filename=sync_path)
    except (OSError, SyntaxError):
        return _FALLBACK_GOOGLE_GATEWAY_IDS

    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
            if "gw_defs" in targets and isinstance(node.value, (ast.Tuple, ast.List)):
                found: list[str] = []
                for elt in node.value.elts:
                    if (
                        isinstance(elt, (ast.Tuple, ast.List))
                        and len(elt.elts) >= 2
                        and isinstance(elt.elts[0], ast.Constant)
                        and isinstance(elt.elts[0].value, str)
                        and isinstance(elt.elts[1], ast.Constant)
                        and isinstance(elt.elts[1].value, str)
                        and elt.elts[1].value.startswith("sync_")
                    ):
                        found.append(elt.elts[0].value)
                if found:
                    return tuple(found)
    return _FALLBACK_GOOGLE_GATEWAY_IDS


def _load_services(repo_root: str) -> list[dict[str, Any]]:
    services_path = os.path.join(repo_root, "config", "services.json")
    with open(services_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, list):
        raise ValueError("services.json 顶层必须是数组")
    return [dict(item) for item in data if isinstance(item, dict)]


def _normalize_rel_path(path_str: str) -> str:
    return str(path_str or "").replace("\\", "/").strip()


def _infer_runtime(entrypoints: tuple[str, ...]) -> str:
    if any(ep.lower().endswith(".exe") for ep in entrypoints):
        return "Go"
    if any(ep.lower().endswith(".py") for ep in entrypoints):
        return "Python"
    return "未知"


def _escape_md_cell(value: Any) -> str:
    text = str(value if value is not None else "").replace("\r\n", " ").replace("\n", " ").strip()
    return text.replace("|", "\\|")


def _tier_sort_key(tier: str) -> tuple[int, str]:
    try:
        return (_COMPUTE_TIER_ORDER.index(tier), tier)
    except ValueError:
        return (len(_COMPUTE_TIER_ORDER), tier)


def collect_inventory(
    repo_root: str | None = None,
    *,
    services: list[dict[str, Any]] | None = None,
    google_service_ids: tuple[str, ...] | list[str] | set[str] | None = None,
    proxy_targets: dict[str, dict[str, Any]] | None = None,
    gateway_entrypoints: dict[str, tuple[str, ...]] | None = None,
    colab_models: tuple[dict[str, Any], ...] | list[dict[str, Any]] | None = None,
    auto_aliases: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None = None,
    mcp_tools: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None = None,
) -> dict[str, Any]:
    """收集离线清单所需的结构化事实数据，不读取任何运行态或敏感文件。"""
    root = os.path.abspath(repo_root or REPO_ROOT)

    raw_services = _load_services(root) if services is None else [dict(s) for s in services]
    google_id_set = set(
        _extract_google_gateway_ids(root) if google_service_ids is None else google_service_ids
    )

    if proxy_targets is None:
        from core import admin_auth

        proxy_targets = admin_auth.PROXY_TARGETS
    if gateway_entrypoints is None:
        from core import preflight

        gateway_entrypoints = preflight._GATEWAY_ENTRYPOINTS
    if colab_models is None:
        from core import colab_studio

        colab_models = colab_studio.COLAB_VIRTUAL_MODELS
    if auto_aliases is None:
        from core import v1_gateway

        auto_aliases = v1_gateway.AUTO_ALIASES
    if mcp_tools is None:
        import mcp_server

        mcp_tools = mcp_server.TOOLS

    service_rows: list[dict[str, Any]] = []
    for svc in raw_services:
        sid = str(svc.get("id") or "").strip()
        is_google = sid in google_id_set
        proxy_info = proxy_targets.get(sid) or {}
        proxy_port = proxy_info.get("proxy_port")
        entrypoints = tuple(gateway_entrypoints.get(sid) or ())
        service_rows.append({
            "id": sid,
            "name": str(svc.get("name") or sid),
            "port": int(svc.get("port") or 0),
            "account_system": "Google 账号托管" if is_google else "独立账号",
            "is_google": is_google,
            "runtime": _infer_runtime(entrypoints),
            "proxy_port": int(proxy_port) if proxy_port else None,
            "default_test_model": str(svc.get("default_test_model") or ""),
            "folder": _normalize_rel_path(str(svc.get("folder") or "")),
            "desc": str(svc.get("desc") or ""),
        })

    colab_rows: list[dict[str, Any]] = []
    tier_counter: Counter[str] = Counter()
    for m in colab_models:
        compute_tier = str(m.get("compute_tier") or "未知")
        tier_counter[compute_tier] += 1
        params = m.get("supported_params") if isinstance(m.get("supported_params"), dict) else {}
        colab_rows.append({
            "id": str(m.get("id") or ""),
            "compute_tier": compute_tier,
            "category": str(m.get("category") or ""),
            "sub_category_label": str(m.get("sub_category_label") or ""),
            "endpoint": str(params.get("endpoint") or ""),
            "use_case": str(m.get("use_case") or ""),
        })

    ordered_tiers = {
        tier: tier_counter[tier]
        for tier in sorted(tier_counter.keys(), key=_tier_sort_key)
    }

    alias_rows: list[dict[str, Any]] = []
    for alias in auto_aliases:
        alias_rows.append({
            "id": str(alias.get("id") or ""),
            "category": str(alias.get("category") or ""),
            "tier": str(alias.get("tier") or ""),
            "targets": [str(t) for t in (alias.get("targets") or [])],
            "protocols": [str(p) for p in (alias.get("protocols") or [])],
            "use_case": str(alias.get("use_case") or ""),
        })

    tool_rows: list[dict[str, Any]] = []
    for tool in mcp_tools:
        schema = tool.get("inputSchema") if isinstance(tool.get("inputSchema"), dict) else {}
        props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        required = [str(r) for r in (schema.get("required") or [])]
        required_set = set(required)
        optional_params: list[str] = []
        for pname, pmeta in props.items():
            if pname in required_set:
                continue
            if isinstance(pmeta, dict) and "default" in pmeta:
                default_val = json.dumps(pmeta["default"], ensure_ascii=False)
                optional_params.append(f"{pname}={default_val}")
            else:
                optional_params.append(str(pname))
        tool_rows.append({
            "name": str(tool.get("name") or ""),
            "required": required,
            "optional": optional_params,
            "description": str(tool.get("description") or ""),
        })

    google_count = sum(1 for s in service_rows if s["is_google"])
    non_google_count = len(service_rows) - google_count
    proxy_rows = [
        {"id": s["id"], "name": s["name"], "proxy_port": s["proxy_port"]}
        for s in service_rows
        if s["proxy_port"]
    ]

    return {
        "counts": {
            "services_total": len(service_rows),
            "google_services": google_count,
            "non_google_services": non_google_count,
            "admin_proxies": len(proxy_rows),
            "colab_models": len(colab_rows),
            "colab_by_tier": ordered_tiers,
            "auto_aliases": len(alias_rows),
            "mcp_tools": len(tool_rows),
        },
        "services": service_rows,
        "admin_proxies": proxy_rows,
        "colab_models": colab_rows,
        "auto_aliases": alias_rows,
        "mcp_tools": tool_rows,
    }


def render_inventory_markdown(inventory: dict[str, Any]) -> str:
    """将结构化清单渲染为确定性的 Markdown 文档（LF 换行，不含时间戳或本机绝对路径）。"""
    counts = inventory["counts"]
    services = inventory["services"]
    proxies = inventory["admin_proxies"]
    colab_models = inventory["colab_models"]
    auto_aliases = inventory["auto_aliases"]
    mcp_tools = inventory["mcp_tools"]

    tier_summary = " / ".join(
        f"{tier} {cnt}" for tier, cnt in counts["colab_by_tier"].items()
    )
    proxy_summary = (
        "、".join(f"`{p['id']}` (`:{p['proxy_port']}`)" for p in proxies)
        if proxies
        else "无"
    )
    google_names = "、".join(f"`{s['name']}`" for s in services if s["is_google"])
    non_google_names = "、".join(f"`{s['name']}`" for s in services if not s["is_google"])

    lines: list[str] = [
        "<!-- Auto-generated by scripts/generate_inventory.py. Do not edit manually. -->",
        "# PrismGate 离线能力清单（自动生成）",
        "",
        "> 本文档由 [`scripts/generate_inventory.py`](../scripts/generate_inventory.py) 直接从仓库配置与源码注册表离线生成（零网络请求、不读取本机运行态数据），用于在 CI 中校验文档与代码实现是否漂移。",
        ">",
        "> - 重新生成：`python scripts/generate_inventory.py`",
        "> - 漂移校验：`python scripts/generate_inventory.py --check`",
        "",
        "## 数量总览",
        "",
        "| 维度 | 当前数量 | 口径与事实源 |",
        "| :--- | :---: | :--- |",
        f"| 内置 2API 网关总数 | **{counts['services_total']}** | 来自 `config/services.json`（含 {counts['google_services']} 个 Google 账号托管服务 + {counts['non_google_services']} 个独立账号服务） |",
        f"| Google 账号托管服务 | **{counts['google_services']}** | 来自 `core/account_sync.py`：{google_names} |",
        f"| 独立账号服务 | **{counts['non_google_services']}** | 非 Google 账号体系：{non_google_names or '无'} |",
        f"| 本机免密管理代理 | **{counts['admin_proxies']}** | 来自 `core/admin_auth.py`：{proxy_summary} |",
        f"| Colab 开源算力虚拟模型（`colab/*`） | **{counts['colab_models']}** | 来自 `core/colab_studio.py`（分层：{tier_summary}）；已包含在 `GET /v1/models` 目录中，统计模型总数时不再重复相加 |",
        f"| 智能路由别名（`auto/*`） | **{counts['auto_aliases']}** | 来自 `core/v1_gateway.py`；首页「模型」计数会排除路由别名，单独计作「自动路由」 |",
        f"| 本机 MCP Server 工具 | **{counts['mcp_tools']}** | 来自 `mcp_server.py` 的 `TOOLS` 声明 |",
        "",
        "## 1. 内置 2API 网关服务（`config/services.json`）",
        "",
        f"当前共内置 **{counts['services_total']}** 个本地 2API 网关服务，其中 **{counts['google_services']}** 个由 Google 账号托管统一续登同步，**{counts['non_google_services']}** 个使用独立账号体系。",
        "",
        "| ID | 名称 | 端口 | 账号体系 | 运行时 | 免密代理 | 默认体检模型 | 源码目录 | 说明 |",
        "| :--- | :--- | :---: | :--- | :---: | :---: | :--- | :--- | :--- |",
    ]

    for svc in services:
        proxy_cell = f"`:{svc['proxy_port']}`" if svc["proxy_port"] else "—"
        default_model = f"`{svc['default_test_model']}`" if svc["default_test_model"] else "—"
        lines.append(
            "| "
            + " | ".join([
                f"`{_escape_md_cell(svc['id'])}`",
                _escape_md_cell(svc["name"]),
                f"`:{svc['port']}`",
                _escape_md_cell(svc["account_system"]),
                _escape_md_cell(svc["runtime"]),
                proxy_cell,
                default_model,
                f"`{_escape_md_cell(svc['folder'])}`",
                _escape_md_cell(svc["desc"]),
            ])
            + " |"
        )

    lines.extend([
        "",
        "## 2. Colab 开源算力虚拟模型（`core/colab_studio.py`）",
        "",
        f"共声明 **{counts['colab_models']}** 个 `colab/*` 虚拟模型（分层：{tier_summary}）。这 {counts['colab_models']} 个条目会自动曝光在 `GET /v1/models` 目录中，已计入目录总数，不能再额外相加。",
        "",
        "| 模型 ID | 算力层 | 大类 | 细分能力 | 接入端点 | 用途说明 |",
        "| :--- | :---: | :---: | :--- | :--- | :--- |",
    ])

    for m in colab_models:
        endpoint_cell = f"`{_escape_md_cell(m['endpoint'])}`" if m["endpoint"] else "—"
        lines.append(
            "| "
            + " | ".join([
                f"`{_escape_md_cell(m['id'])}`",
                _escape_md_cell(m["compute_tier"]),
                f"`{_escape_md_cell(m['category'])}`",
                _escape_md_cell(m["sub_category_label"]),
                endpoint_cell,
                _escape_md_cell(m["use_case"]),
            ])
            + " |"
        )

    lines.extend([
        "",
        "## 3. 智能路由别名（`core/v1_gateway.py`）",
        "",
        f"共声明 **{counts['auto_aliases']}** 个 `auto/*` 语义化路由别名，按「免积分主力优先 → 高阶兜底」自动选型与容灾；首页摘要会将其与实际模型分开展示。",
        "",
        "| 别名 ID | 大类 | 梯队 | 候选目标链 | 支持协议 | 用途说明 |",
        "| :--- | :---: | :---: | :--- | :--- | :--- |",
    ])

    for alias in auto_aliases:
        targets_cell = " → ".join(f"`{_escape_md_cell(t)}`" for t in alias["targets"])
        protocols_cell = ", ".join(f"`{_escape_md_cell(p)}`" for p in alias["protocols"])
        lines.append(
            "| "
            + " | ".join([
                f"`{_escape_md_cell(alias['id'])}`",
                f"`{_escape_md_cell(alias['category'])}`",
                _escape_md_cell(alias["tier"]),
                targets_cell or "—",
                protocols_cell or "—",
                _escape_md_cell(alias["use_case"]),
            ])
            + " |"
        )

    lines.extend([
        "",
        "## 4. 本机 MCP Server 工具（`mcp_server.py`）",
        "",
        f"共声明 **{counts['mcp_tools']}** 个 stdio JSON-RPC 2.0 工具：",
        "",
        "| 工具名 | 必填参数 | 可选参数 | 说明 |",
        "| :--- | :--- | :--- | :--- |",
    ])

    for tool in mcp_tools:
        req_cell = ", ".join(f"`{_escape_md_cell(r)}`" for r in tool["required"]) or "无"
        opt_cell = ", ".join(f"`{_escape_md_cell(o)}`" for o in tool["optional"]) or "无"
        lines.append(
            "| "
            + " | ".join([
                f"`{_escape_md_cell(tool['name'])}`",
                req_cell,
                opt_cell,
                _escape_md_cell(tool["description"]),
            ])
            + " |"
        )

    lines.append("")
    return "\n".join(lines)


def generate_markdown(repo_root: str | None = None) -> str:
    return render_inventory_markdown(collect_inventory(repo_root=repo_root))


def check_inventory(output_path: str, expected_markdown: str) -> tuple[bool, str]:
    """比对目标文件与最新生成内容，兼容 Windows CRLF 检出。"""
    expected_norm = expected_markdown.replace("\r\n", "\n")
    if not os.path.isfile(output_path):
        return (
            False,
            f"清单文件不存在: {output_path}\n请运行: python scripts/generate_inventory.py",
        )
    with open(output_path, "r", encoding="utf-8") as f:
        actual_norm = f.read().replace("\r\n", "\n")
    if actual_norm == expected_norm:
        return True, f"清单一致，无漂移: {output_path}"

    diff_lines = list(
        difflib.unified_diff(
            actual_norm.splitlines(keepends=True),
            expected_norm.splitlines(keepends=True),
            fromfile="current (on disk)",
            tofile="expected (generated)",
        )
    )
    diff_text = "".join(diff_lines)
    msg = (
        f"检测到离线能力清单漂移: {output_path}\n"
        f"请运行 `python scripts/generate_inventory.py` 更新清单后重试。\n\n"
        f"{diff_text}"
    )
    return False, msg


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="根据 services.json、Colab 注册表、自动路由与 MCP 工具声明生成离线可复现清单并校验漂移。"
    )
    parser.add_argument(
        "--output",
        default=os.path.join(REPO_ROOT, DEFAULT_OUTPUT_REL),
        help="输出 Markdown 文件路径（默认 docs/inventory.md）",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="仅检查目标文件与生成结果是否一致，存在漂移时返回非零退出码",
    )
    parser.add_argument(
        "--stdout",
        action="store_true",
        help="将生成的 Markdown 输出到标准输出，不写入文件",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="将采集到的结构化清单以 JSON 输出到标准输出，不写入文件",
    )
    args = parser.parse_args(argv)

    inventory = collect_inventory()
    if args.json:
        sys.stdout.write(json.dumps(inventory, ensure_ascii=False, indent=2) + "\n")
        return 0

    markdown = render_inventory_markdown(inventory)
    if args.stdout:
        sys.stdout.write(markdown)
        return 0

    if args.check:
        ok, message = check_inventory(args.output, markdown)
        stream = sys.stdout if ok else sys.stderr
        stream.write(message.rstrip("\n") + "\n")
        return 0 if ok else 1

    out_dir = os.path.dirname(os.path.abspath(args.output))
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    with open(args.output, "w", encoding="utf-8", newline="\n") as f:
        f.write(markdown)
    sys.stdout.write(f"已生成离线能力清单: {args.output}\n")
    return 0


if __name__ == "__main__":
    # Windows 重定向到管道时默认编码可能为 GBK，统一 CLI 输出与文档编码。
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    raise SystemExit(main())

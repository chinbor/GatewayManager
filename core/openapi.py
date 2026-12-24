# -*- coding: utf-8 -*-
"""PrismGate 精简 OpenAPI 3.0.3 规范生成（无第三方依赖）。"""
from __future__ import annotations

from typing import Any


def build_openapi_spec(port: int = 18999) -> dict[str, Any]:
    """返回 PrismGate /v1 聚合与管理 API 的 OpenAPI 3.0.3 描述文档。"""
    return {
        "openapi": "3.0.3",
        "info": {
            "title": "PrismGate Unified Gateway API",
            "version": "1.0.0",
            "description": "PrismGate 本地统一多模型聚合网关（OpenAI 兼容端点、异步任务队列、智能路由与可观测性）。Grok 模型使用 Web/、Build/、Console/ 前缀，默认仅开放 Web。",
        },
        "servers": [{"url": f"http://127.0.0.1:{int(port)}"}],
        "components": {
            "securitySchemes": {
                "bearerAuth": {"type": "http", "scheme": "bearer"},
            }
        },
        "paths": {
            "/v1/models": {
                "get": {
                    "summary": "列出聚合模型与能力档案",
                    "security": [{"bearerAuth": []}],
                    "responses": {"200": {"description": "OpenAI 格式模型列表，含 cost_type、metrics、supported_params"}},
                }
            },
            "/v1/chat/completions": {
                "post": {
                    "summary": "统一对话与多模态入口",
                    "security": [{"bearerAuth": []}],
                    "responses": {"200": {"description": "对话响应或 SSE 流"}},
                }
            },
            "/v1/images/generations": {
                "post": {
                    "summary": "同步图像生成",
                    "security": [{"bearerAuth": []}],
                    "responses": {"200": {"description": "生成图像列表"}},
                }
            },
            "/v1/images/tasks": {
                "post": {
                    "summary": "提交异步图像生成任务",
                    "security": [{"bearerAuth": []}],
                    "parameters": [
                        {"name": "Idempotency-Key", "in": "header", "schema": {"type": "string"}},
                        {"name": "X-Client-Id", "in": "header", "schema": {"type": "string"}},
                        {"name": "X-Task-Priority", "in": "header", "schema": {"type": "integer", "enum": [0, 1, 2]}},
                        {"name": "X-Routing-Strategy", "in": "header", "schema": {"type": "string", "enum": ["balanced", "free", "fast", "quality", "stable", "cost"]}},
                    ],
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "required": ["model", "prompt"],
                                    "properties": {
                                        "model": {"type": "string"},
                                        "prompt": {"type": "string"},
                                        "n": {"type": "integer", "default": 1},
                                        "aspect_ratio": {"type": "string"},
                                        "images": {"type": "array", "items": {"type": "string"}},
                                        "routing_strategy": {"type": "string", "enum": ["balanced", "free", "fast", "quality", "stable", "cost"]},
                                    },
                                }
                            }
                        },
                    },
                    "responses": {"200": {"description": "任务已排队（含 routing_reason）"}, "409": {"description": "幂等键冲突"}, "429": {"description": "队列已满"}},
                }
            },
            "/v1/videos": {
                "post": {
                    "summary": "提交异步视频生成任务",
                    "security": [{"bearerAuth": []}],
                    "responses": {"200": {"description": "任务已排队"}},
                }
            },
            "/v1/audio/tasks": {
                "post": {
                    "summary": "提交异步音频/音乐生成任务",
                    "security": [{"bearerAuth": []}],
                    "responses": {"200": {"description": "任务已排队"}},
                }
            },
            "/api/status": {
                "get": {"summary": "查看管理器与各底层网关运行状态", "responses": {"200": {"description": "运行状态"}}}
            },
            "/api/v1-gateway/capabilities": {
                "get": {"summary": "获取精简模型能力档案与支持的路由策略", "responses": {"200": {"description": "能力索引"}}}
            },
            "/api/v1-gateway/route-preview": {
                "get": {
                    "summary": "预检模型路由决策与候选排序原因",
                    "parameters": [
                        {"name": "model", "in": "query", "required": True, "schema": {"type": "string"}},
                        {"name": "strategy", "in": "query", "schema": {"type": "string"}},
                    ],
                    "responses": {"200": {"description": "决策详情"}},
                }
            },
            "/api/v1-gateway/analytics": {
                "get": {
                    "summary": "查询真实历史任务统计分析",
                    "parameters": [{"name": "days", "in": "query", "schema": {"type": "integer", "default": 30}}],
                    "responses": {"200": {"description": "统计报告"}},
                }
            },
            "/api/v1-gateway/assets": {
                "get": {"summary": "列出本地资产索引", "responses": {"200": {"description": "资产列表"}}}
            },
            "/api/v1-gateway/assets/{id}": {
                "get": {
                    "summary": "读取或下载本地落盘资产文件",
                    "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "string"}}],
                    "responses": {"200": {"description": "资产二进制内容"}, "404": {"description": "资产不存在"}},
                }
            },
            "/api/v1-gateway/diagnostics": {
                "get": {"summary": "导出脱敏诊断包 JSON", "responses": {"200": {"description": "脱敏诊断报告"}}}
            },
            "/api/v1-gateway/keys": {
                "get": {"summary": "列出子 API Key（脱敏）", "responses": {"200": {"description": "Key 列表"}}},
                "post": {"summary": "创建新的客户端子 API Key", "responses": {"200": {"description": "返回新 Key（明文仅展示一次）"}}},
            },
            "/api/v1-gateway/keys/revoke": {
                "post": {
                    "summary": "吊销指定子 API Key",
                    "requestBody": {"required": True, "content": {"application/json": {"schema": {"type": "object", "required": ["id"], "properties": {"id": {"type": "string"}}}}}},
                    "responses": {"200": {"description": "已吊销"}, "404": {"description": "未找到或已吊销"}},
                }
            },
        },
    }

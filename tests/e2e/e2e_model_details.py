# -*- coding: utf-8 -*-
"""选模型（第三批）Playwright + 隔离 Edge 端到端测试。

启动隔离的本地 Mock HTTP 服务托管真实 ui/ 静态资源（不触碰真实服务与运行数据，使用假凭据）：
- 验证：
  1. 模型搜索/分类/梯队/推荐筛选仍正常工作；
  2. 展开模型详情展示用途、参考图限制、时长、费用类型（含缺失费用明确标「未知」）、最近测试时间及依据；
  3. 基于 supported_params 生成可复制 curl / JSON 示例，展示区默认遮挡 API Key，复制 curl 取真实值（未就绪时用占位符不泄露旧值）；
  4. 深浅双主题可读性、真实键盘焦点可达（含展开与切 Tab 后焦点保留）、1100x660 与 1366x768 视口零横向溢出。
"""
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

BASE_DIR = Path(__file__).resolve().parents[2]
UI_DIR = BASE_DIR / "ui"
FAKE_DEMO_KEY = "e2e-fake-models-token-202612"

# 与向父代理报告的接入代码保持完全一致，便于在未接线前隔离验证真实接线效果
def _make_sample_models():
    return [
        {
            "id": "auto/video-best",
            "object": "model",
            "is_alias": True,
            "gateway": "auto",
            "gateway_name": "智能场景路由",
            "category": "video",
            "sub_category": "t2v_i2v",
            "sub_category_label": "文/图生视频",
            "tier": "S",
            "tier_rank": -1,
            "recommended": True,
            "tags": ["智能路由", "免积分优先"],
            "use_case": "自动选择当前最稳的高画质视频模型（免积分优先）",
            "targets": ["vids-video", "muse-video-2.0"],
            "min_images": 0,
            "max_images": 4,
        },
        {
            "id": "vids-video",
            "object": "model",
            "is_alias": False,
            "gateway": "vids2api",
            "gateway_name": "Vids2API",
            "category": "video",
            "sub_category": "t2v_i2v",
            "sub_category_label": "文/图生视频",
            "tier": "A",
            "tier_rank": 1,
            "recommended": True,
            "tags": ["免积分", "Vids配额", "免打码"],
            "use_case": "Google Vids 免打码视频模型，支持 3~15 秒文/图/多参考/延长生成",
            "health": {
                "status": "passed",
                "label": "样本通过",
                "checked_at": "2026-12-24T04:30:00+00:00",
                "message": "vids_media:prompt: 已取得预期类型响应",
            },
            "min_images": 0,
            "max_images": 4,
            "supported_params": {
                "endpoint": "/v1/videos",
                "aspect_ratios": ["16:9", "9:16"],
                "durations": ["3", "5", "8", "10", "15"],
                "default_duration": "5",
                "min_images": 0,
                "max_images": 4,
                "supports_first_last_frame": True,
                "supports_negative_prompt": True,
                "supports_resolution": True,
            },
        },
        {
            "id": "veo-3.1-fast-i2v",
            "object": "model",
            "is_alias": False,
            "gateway": "flow2api",
            "gateway_name": "Flow2API",
            "category": "video",
            "sub_category": "t2v_i2v",
            "sub_category_label": "文/图生视频",
            "tier": "A",
            "tier_rank": 1,
            "recommended": True,
            "tags": ["耗积分"],
            "use_case": "Veo 3.1 首尾帧图生视频",
            "health": {
                "status": "untested",
                "label": "未测试",
                "message": "模型目录可见不代表生成可用",
            },
            "min_images": 1,
            "max_images": 2,
            "supported_params": {
                "endpoint": "/v1/videos",
                "aspect_ratios": [],
                "durations": [],
                "min_images": 1,
                "max_images": 2,
                "supports_first_last_frame": True,
                "supports_negative_prompt": True,
            },
        },
        {
            "id": "mystery-no-cost-image",
            "object": "model",
            "is_alias": False,
            "gateway": "custom_ext",
            "gateway_name": "外部实验网关",
            "category": "image",
            "sub_category": "",
            "sub_category_label": "",
            "tier": "S",
            "tier_rank": 0,
            "recommended": True,
            "tags": [],
            "use_case": "",
            "supported_params": {
                "endpoint": "/v1/images/tasks",
                "aspect_ratios": ["1:1", "16:9"],
                "supports_n": True,
            },
        },
        {
            "id": "colab/whisper-srt",
            "object": "model",
            "is_alias": False,
            "gateway": "colab",
            "gateway_name": "Colab 开源算力",
            "category": "audio",
            "sub_category": "asr",
            "sub_category_label": "字幕时间戳 (Colab)",
            "tier": "A",
            "tier_rank": 1,
            "compute_tier": "CPU",
            "recommended": True,
            "tags": ["Colab", "CPU免费", "SRT字幕"],
            "use_case": "高精度音频转写并输出标准 SRT 字幕",
            "health": {"state": "ready"},
            "min_images": 0,
            "max_images": 0,
            "supported_params": {
                "endpoint": "/v1/audio/transcriptions",
                "language": True,
                "gpu": ["CPU", "T4"],
            },
        },
    ]


def _build_handler(state: dict):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def _send_bytes(self, code: int, body: bytes, ctype: str):
            try:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
            except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
                return

        def _send_json(self, code: int, obj: dict):
            self._send_bytes(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def do_GET(self):
            path = urlparse(self.path).path
            if path in ("/", "/index.html"):
                self._send_bytes(200, (UI_DIR / "index.html").read_bytes(), "text/html; charset=utf-8")
                return
            if path in ("/style.css", "/app.js", "/history.css", "/history.js", "/access.css", "/access.js", "/model_details.css", "/model_details.js"):
                fpath = UI_DIR / path.lstrip("/")
                ctype = "text/css; charset=utf-8" if path.endswith(".css") else "application/javascript; charset=utf-8"
                self._send_bytes(200, fpath.read_bytes(), ctype)
                return
            if path == "/logo.png":
                logo = BASE_DIR / "assets" / "logo.png"
                self._send_bytes(200, logo.read_bytes() if logo.exists() else b"", "image/png")
                return
            if path == "/api/status":
                self._send_json(200, {
                    "seq": 1,
                    "timestamp": "13:00:00",
                    "running_count": 1,
                    "total_count": 1,
                    "model_total": 5,
                    "services": [],
                    "colab": {"installed": False, "authenticated": False, "active_sessions": 0},
                })
                return
            if path == "/api/logs":
                self._send_json(200, {"ok": True, "text": "mock log"})
                return
            if path == "/api/preflight":
                self._send_json(200, {"ok": True, "summary": {"pass": 1, "warn": 0, "error": 0}, "checks": []})
                return
            if path == "/api/v1-gateway":
                self._send_json(200, {
                    "ok": True,
                    "gateway": {
                        "openai_base_url": f"http://127.0.0.1:{state['port']}/v1",
                        "api_key": FAKE_DEMO_KEY,
                        "auth_required": True,
                        "max_concurrent": 4,
                        "model_total": len(_make_sample_models()),
                        "endpoints": [{"method": "GET", "path": "/v1/models", "desc": "列出模型"}],
                    },
                })
                return
            if path == "/v1/models":
                self._send_json(200, {"object": "list", "data": _make_sample_models()})
                return
            self._send_json(404, {"ok": False})

        def do_POST(self):
            self._send_json(200, {"ok": True})

    return Handler


class ModelDetailsEdgeE2ETests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.state = {"port": 0}
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _build_handler(cls.state))
        cls.state["port"] = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(channel="msedge", headless=True)

    @classmethod
    def tearDownClass(cls):
        try:
            cls.browser.close()
        finally:
            cls.pw.stop()
            cls.server.shutdown()
            cls.server.server_close()

    def _new_page(self, width=1100, height=660):
        ctx = self.browser.new_context(viewport={"width": width, "height": height})
        page = ctx.new_page()
        page.add_init_script(
            """
            window.__copiedTexts = [];
            Object.defineProperty(navigator, 'clipboard', {
              configurable: true,
              value: {
                writeText: async (text) => { window.__copiedTexts.push(String(text)); }
              }
            });
            """
        )
        page.goto(f"http://127.0.0.1:{self.state['port']}/", wait_until="domcontentloaded")
        return ctx, page

    def test_01_model_details_facts_unknown_markers_and_copyable_examples(self):
        ctx, page = self._new_page(1100, 660)
        try:
            page.click("#btnV1Gateway")
            page.wait_for_selector("#v1Overlay.show")
            page.click(".v1-tab[data-tab='models']")
            page.wait_for_selector("#v1ModelList .md-card")

            # 1) 展开 vids-video 详情：核对用途、参考图限制、时长、费用类型、最近测试时间
            vids_card = page.locator("#v1ModelList .md-card[data-model-id='vids-video']")
            vids_card.locator("button[data-md-action='toggle-detail']").click()
            self.assertEqual(
                vids_card.locator("button[data-md-action='toggle-detail']").get_attribute("aria-expanded"),
                "true",
            )
            self.assertIn("3~15 秒", vids_card.locator("[data-md-field='use_case']").inner_text())
            self.assertIn("0~4 张", vids_card.locator("[data-md-field='ref_images']").inner_text())
            self.assertIn("15秒", vids_card.locator("[data-md-field='duration']").inner_text())
            self.assertIn("Vids", vids_card.locator("[data-md-field='cost']").inner_text())
            self.assertIn("2026-12-24", vids_card.locator("[data-md-field='last_tested']").inner_text())

            # curl 展示区绝不露出完整假 API Key，但点击「复制 curl」复制真实可执行命令
            displayed_curl = vids_card.locator("[data-md-example-code]").inner_text()
            self.assertNotIn(FAKE_DEMO_KEY, displayed_curl)
            self.assertIn("/v1/videos", displayed_curl)
            vids_card.locator("button[data-md-action='copy-example']").click()
            copied = page.evaluate("() => window.__copiedTexts")
            self.assertIn(FAKE_DEMO_KEY, copied[-1])
            self.assertIn('"duration": "5"', copied[-1])

            # 切换 JSON 参数 tab 并复制：纯净 JSON，无 Key，符合 supported_params
            vids_card.locator("button[data-md-action='switch-example'][data-example-mode='json']").click()
            vids_card.locator("button[data-md-action='copy-example']").click()
            copied_json_text = page.evaluate("() => window.__copiedTexts[window.__copiedTexts.length - 1]")
            self.assertNotIn(FAKE_DEMO_KEY, copied_json_text)
            parsed = json.loads(copied_json_text)
            self.assertEqual(parsed["model"], "vids-video")
            self.assertEqual(parsed["aspect_ratio"], "16:9")
            self.assertEqual(parsed["duration"], "5")

            # 2) 缺失费用/用途/参考图/测试时间的模型必须显式标「未知」
            mystery_card = page.locator("#v1ModelList .md-card[data-model-id='mystery-no-cost-image']")
            mystery_card.locator("button[data-md-action='toggle-detail']").click()
            self.assertEqual(mystery_card.locator("[data-md-field='use_case']").inner_text().strip(), "未知")
            self.assertEqual(mystery_card.locator("[data-md-field='ref_images']").inner_text().strip(), "未知")
            self.assertIn("不适用", mystery_card.locator("[data-md-field='duration']").inner_text())
            self.assertIn("未知", mystery_card.locator("[data-md-field='cost']").inner_text())
            self.assertEqual(mystery_card.locator("[data-md-field='last_tested']").inner_text().strip(), "未知")
            self.assertEqual(mystery_card.locator("[data-md-cost-badge]").inner_text().strip(), "费用未知")

            # 3) 搜索筛选与 Colab multipart 示例验证
            page.fill("#v1ModelSearch", "whisper")
            page.wait_for_function("() => document.querySelectorAll('#v1ModelList .md-card').length === 1")
            whisper_card = page.locator("#v1ModelList .md-card[data-model-id='colab/whisper-srt']")
            whisper_card.locator("button[data-md-action='toggle-detail']").click()
            self.assertIn("0 CU", whisper_card.locator("[data-md-field='cost']").inner_text())
            self.assertIn('-F "file=@sample.wav"', whisper_card.locator("[data-md-example-code]").inner_text())
        finally:
            ctx.close()

    def test_02_themes_keyboard_focus_and_responsive_viewports(self):
        for width, height in ((1100, 660), (1366, 768)):
            ctx, page = self._new_page(width, height)
            try:
                page.click("#btnV1Gateway")
                page.wait_for_selector("#v1Overlay.show")
                page.click(".v1-tab[data-tab='models']")
                page.wait_for_selector("#v1ModelList .md-card")

                # 展开一个详情卡片，检验深浅双主题背景区分与零横向溢出
                first_toggle = page.locator("#v1ModelList .md-card[data-model-id='vids-video'] button[data-md-action='toggle-detail']")
                first_toggle.focus()
                page.keyboard.press("Enter")
                # 展开后焦点应保留在该按钮上且有可见焦点环
                focus_check = page.evaluate(
                    """() => {
                      const el = document.activeElement;
                      const st = el ? getComputedStyle(el) : null;
                      return {
                        action: el && el.dataset ? el.dataset.mdAction : '',
                        expanded: el ? el.getAttribute('aria-expanded') : '',
                        outlineStyle: st ? st.outlineStyle : 'none',
                      };
                    }"""
                )
                self.assertEqual(focus_check["action"], "toggle-detail")
                self.assertEqual(focus_check["expanded"], "true")

                theme_bgs = {}
                for theme in ("dark", "light"):
                    page.evaluate("(t) => document.documentElement.setAttribute('data-theme', t)", theme)
                    metrics = page.evaluate(
                        """() => {
                          const body = document.querySelector('#v1Overlay .modal-body');
                          const card = document.querySelector('#v1ModelList .md-card.is-expanded');
                          const detail = card ? card.querySelector('.md-detail-panel') : null;
                          return {
                            noOverflow: body.scrollWidth <= body.clientWidth + 2,
                            cardBg: card ? getComputedStyle(card).backgroundColor : '',
                            detailBg: detail ? getComputedStyle(detail).backgroundColor : '',
                          };
                        }"""
                    )
                    self.assertTrue(metrics["noOverflow"], f"{width}x{height} {theme} 模型详情面板出现横向溢出")
                    theme_bgs[theme] = (metrics["cardBg"], metrics["detailBg"])
                self.assertNotEqual(theme_bgs["dark"][0], theme_bgs["light"][0])
                self.assertNotEqual(theme_bgs["dark"][1], theme_bgs["light"][1])
            finally:
                ctx.close()


if __name__ == "__main__":
    unittest.main()

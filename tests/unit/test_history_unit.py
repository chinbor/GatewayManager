# -*- coding: utf-8 -*-
"""第三批「查历史」单元测试：持久化迁移、安全快照脱敏、ID查询、时间分页、日志定位、重试校验与前端辅助函数。"""
import json
import sqlite3
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from core import model_health, task_history, v1_gateway, v1_task_store

BASE_DIR = Path(__file__).resolve().parents[2]


class TaskHistoryUnitTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.temp.name) / "v1-tasks.db")
        self.health_patch = patch.object(model_health, "PATH", str(Path(self.temp.name) / "health.json"))
        self.db_patch = patch.object(v1_gateway, "_TASK_DB_PATH", self.db_path)
        self.health_patch.start()
        self.db_patch.start()
        with v1_gateway._TASK_LOCK:
            v1_gateway._TASKS.clear()
            v1_gateway._TASK_DB_READY = False

    def tearDown(self):
        with v1_gateway._TASK_LOCK:
            v1_gateway._TASKS.clear()
            v1_gateway._TASK_DB_READY = False
        self.db_patch.stop()
        self.health_patch.stop()
        self.temp.cleanup()

    def test_01_legacy_schema_migration_and_legacy_task_blocks_retry(self):
        """旧版 13 列 v1_tasks 表应平滑迁移，且旧记录因缺少参数快照被禁止直接重试。"""
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute(
                """
                CREATE TABLE v1_tasks (
                    id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    status TEXT NOT NULL,
                    model TEXT NOT NULL,
                    service TEXT NOT NULL,
                    prompt TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    error TEXT DEFAULT '',
                    text TEXT DEFAULT '',
                    video_media_id TEXT DEFAULT '',
                    failover INTEGER DEFAULT 0,
                    media_json TEXT DEFAULT '{}'
                )
                """
            )
            now = time.time() - 100
            conn.execute(
                """
                INSERT INTO v1_tasks
                (id, kind, status, model, service, prompt, created_at, updated_at, error, text, video_media_id, failover, media_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                ("legacy-task-001", "video", "failed", "veo-3.1-lite", "flow2api", "旧版提示词", now, now + 5, "HTTP 502", "", "", 0, "{}"),
            )
            conn.commit()
        finally:
            conn.close()

        code, detail_res = v1_gateway.get_task_history_detail("legacy-task-001")
        self.assertEqual(code, 200)
        detail = detail_res["task"]
        self.assertEqual(detail["id"], "legacy-task-001")
        self.assertFalse(detail["retry_preview"]["can_retry"])
        self.assertIsNone(detail["retry_preview"]["payload"])
        self.assertTrue(any("快照" in r for r in detail["retry_preview"]["blocking_reasons"]))

    def test_02_snapshot_redacts_secrets_and_blocks_inline_or_sensitive_media(self):
        """快照严禁保存密钥/邮箱/内联媒体/带签名 URL，且存在缺失字段时必须禁止重试。"""
        inline_img = "data:image/png;base64," + ("A" * 5000)
        signed_vid = "https://cdn.example.com/clip.mp4?token=super-secret-tok"
        raw_payload = {
            "model": "auto/video-best",
            "prompt": "海浪拍打礁石",
            "aspect_ratio": "16:9",
            "duration": "5",
            "images": [inline_img],
            "source_videos": [signed_vid],
            "api_key": "gm_should_never_be_saved",
            "authorization": "Bearer gm_secret",
            "email": "user@example.com",
        }
        norm_params = {
            "prompt": "海浪拍打礁石",
            "images": [inline_img],
            "source_videos": [signed_vid],
            "aspect_ratio": "16:9",
            "duration": "5",
            "n": 1,
            "keep_url": False,
            "email": "user@example.com",
        }
        snap = task_history.build_request_snapshot(
            "video",
            raw_payload,
            norm_params,
            requested_model="auto/video-best",
            resolved_model="omni-1.2-flash",
            resolved_service="flow2api",
        )
        dumped = json.dumps(snap, ensure_ascii=False)
        self.assertNotIn("gm_should_never_be_saved", dumped)
        self.assertNotIn("gm_secret", dumped)
        self.assertNotIn("user@example.com", dumped)
        self.assertNotIn("data:image/png;base64,", dumped)
        self.assertNotIn("super-secret-tok", dumped)
        self.assertFalse(snap["replayable"])

        omitted_names = {x["field"] for x in snap["omitted_fields"]}
        self.assertTrue({"images", "source_videos", "email"}.issubset(omitted_names))

        preview = task_history.build_retry_preview(
            {
                "id": "t-blocked",
                "kind": "video",
                "status": "failed",
                "model": "omni-1.2-flash",
                "service": "flow2api",
                "request_snapshot": snap,
            }
        )
        self.assertFalse(preview["can_retry"])
        self.assertIsNone(preview["payload"])
        self.assertGreaterEqual(len(preview["blocking_reasons"]), 3)

    def test_03_snapshot_replayable_for_clean_params_and_long_prompt_guard(self):
        """干净参数与安全外部短 URL 可完整恢复；超长被截断的 prompt 应禁止静默重试。"""
        clean_snap = task_history.build_request_snapshot(
            "image",
            {
                "model": "auto/image-best",
                "prompt": "赛博朋克城市夜景，霓虹倒影",
                "aspect_ratio": "16:9",
                "negative_prompt": "blurry",
                "n": 2,
                "images": ["https://assets.example.com/ref/cat.png"],
            },
            {
                "prompt": "赛博朋克城市夜景，霓虹倒影",
                "aspect_ratio": "16:9",
                "negative_prompt": "blurry",
                "n": 2,
                "images": ["https://assets.example.com/ref/cat.png"],
                "keep_url": False,
            },
            requested_model="auto/image-best",
            resolved_model="gemini-nano-banana-3",
            resolved_service="aistudio2api",
        )
        self.assertTrue(clean_snap["replayable"])
        preview = task_history.build_retry_preview(
            {
                "id": "t-ok",
                "kind": "image",
                "status": "succeeded",
                "model": "gemini-nano-banana-3",
                "service": "aistudio2api",
                "request_snapshot": clean_snap,
            }
        )
        self.assertTrue(preview["can_retry"])
        self.assertEqual(preview["endpoint"], "/v1/images/tasks")
        self.assertEqual(preview["payload"]["model"], "auto/image-best")
        self.assertEqual(preview["payload"]["n"], 2)
        self.assertEqual(preview["payload"]["images"], ["https://assets.example.com/ref/cat.png"])
        self.assertTrue(any("消耗" in w for w in preview["warnings"]))

        # 超长 prompt 被截断时应阻断重试
        huge_prompt = "文" * 5000
        trunc_snap = task_history.build_request_snapshot(
            "image",
            {"model": "auto/image-best", "prompt": huge_prompt},
            {"prompt": huge_prompt, "images": [], "n": 1, "keep_url": False},
            requested_model="auto/image-best",
            resolved_model="gemini-nano-banana-3",
            resolved_service="aistudio2api",
        )
        self.assertFalse(trunc_snap["replayable"])
        self.assertEqual(len(trunc_snap["params"]["prompt"]), task_history._MAX_PROMPT_LEN)

    def test_04_time_cursor_pagination_exact_id_lookup_and_summary_detail_split(self):
        """验证同秒时间戳稳定游标分页、精确 ID 查询、筛选以及摘要/详情分离。"""
        v1_gateway._init_task_db()
        base_ts = 1766500000.0
        for i in range(25):
            # 刻意构造部分相同 created_at 测试 (created_at DESC, id DESC) 稳定排序
            ts = base_ts + (i // 3) * 10
            tid = f"hist-task-{i:03d}"
            st = "failed" if i % 5 == 0 else ("cancelled" if i % 7 == 0 else "succeeded")
            svc = "flow2api" if i % 2 == 0 else "aistudio2api"
            kd = "video" if i % 2 == 0 else "image"
            snap = task_history.build_request_snapshot(
                kd,
                {"model": f"model-{i}", "prompt": f"完整提示词内容-{i}-" + ("长" * 100)},
                {"prompt": f"完整提示词内容-{i}-" + ("长" * 100), "images": [], "n": 1, "keep_url": False},
                requested_model=f"model-{i}",
                resolved_model=f"model-{i}",
                resolved_service=svc,
            )
            task_rec = {
                "id": tid,
                "kind": kd,
                "status": st,
                "model": f"model-{i}",
                "requested_model": f"model-{i}",
                "service": svc,
                "prompt": f"完整提示词内容-{i}-" + ("长" * 100),
                "created_at": ts,
                "updated_at": ts + 3.5,
                "error": f"上游 429 限流错误-{i}" if st == "failed" else ("用户已取消" if st == "cancelled" else ""),
                "text": "完整文本结果" * 20,
                "media": {"images": [f"https://cdn.example.com/{i}.png"], "videos": [], "audios": []},
                "attempts": [{"service": svc, "model": f"model-{i}", "ok": st == "succeeded", "error": ""}],
                "request_snapshot": snap,
            }
            v1_task_store.persist_task(self.db_path, task_rec)

        # 逐页游标遍历全部 25 条（每页 8 条 -> 8, 8, 8, 1）
        collected_ids: list[str] = []
        cursor = None
        pages = 0
        while True:
            pages += 1
            res = v1_gateway.list_task_history(
                limit=8,
                before_ts=cursor["before_ts"] if cursor else None,
                before_id=cursor["before_id"] if cursor else "",
            )
            self.assertEqual(res["total"], 25)
            for item in res["tasks"]:
                collected_ids.append(item["id"])
                # 摘要严禁携带大字段
                self.assertTrue({"media", "media_summary", "text", "attempts", "request_snapshot", "retry_preview"}.isdisjoint(item))
                self.assertLessEqual(len(item["prompt_preview"]), 80)
            if not res["has_more"]:
                break
            cursor = res["next_cursor"]
            self.assertIsNotNone(cursor)

        self.assertEqual(pages, 4)
        self.assertEqual(len(collected_ids), 25)
        self.assertEqual(len(set(collected_ids)), 25)

        # 按状态 + 网关筛选
        failed_flow = v1_gateway.list_task_history(status="failed", service="flow2api", limit=50)
        self.assertTrue(all(x["status"] == "failed" and x["service"] == "flow2api" for x in failed_flow["tasks"]))
        self.assertEqual(failed_flow["total"], len(failed_flow["tasks"]))

        # 按完整 ID 精确查询（查最老记录）
        exact = v1_gateway.list_task_history(task_id="hist-task-000")
        self.assertTrue(exact["found"])
        self.assertEqual(len(exact["tasks"]), 1)
        self.assertEqual(exact["tasks"][0]["id"], "hist-task-000")

        miss = v1_gateway.list_task_history(task_id="non-existent-id-999")
        self.assertFalse(miss["found"])
        self.assertEqual(miss["tasks"], [])

        # 按 ID 拉取详情：应包含完整 prompt、attempts、media_summary 与 retry_preview
        status_code, detail_body = v1_gateway.get_task_history_detail("hist-task-000")
        self.assertEqual(status_code, 200)
        d = detail_body["task"]
        self.assertGreater(len(d["prompt"]), 100)
        self.assertEqual(len(d["attempts"]), 1)
        self.assertEqual(d["media_summary"]["counts"]["images"], 1)
        self.assertEqual(d["log_target"]["service"], "flow2api")
        self.assertTrue(d["retry_preview"]["can_retry"])

    def test_05_restart_recovery_preserves_cancelled_and_older_db_tasks(self):
        """验证取消落盘与重启恢复：重启后取消态不丢失、超内存回载上限的老记录仍可查。"""
        v1_gateway._init_task_db()
        now = time.time()
        with v1_gateway._TASK_LOCK:
            v1_gateway._TASKS["cancel-keep"] = {
                "id": "cancel-keep",
                "kind": "video",
                "status": "processing",
                "model": "veo-3.1-lite",
                "requested_model": "auto/video-best",
                "service": "flow2api",
                "prompt": "cancelled prompt",
                "created_at": now - 5,
                "updated_at": now - 4,
            }
            v1_gateway._persist_task(v1_gateway._TASKS["cancel-keep"])

        ok, msg = v1_gateway.cancel_task("cancel-keep")
        self.assertTrue(ok)
        self.assertIn("退款", msg)

        # 插入一条更早的历史并仅留在 SQLite 中（模拟重启后内存只回载少量任务）
        v1_task_store.persist_task(
            self.db_path,
            {
                "id": "very-old-task",
                "kind": "audio",
                "status": "succeeded",
                "model": "lyria-4",
                "requested_model": "auto/music-best",
                "service": "flowmusic2api",
                "prompt": "old music",
                "created_at": now - 9999,
                "updated_at": now - 9990,
                "media": {"audios": ["https://cdn.example.com/old.mp3"]},
            },
        )

        # 模拟进程重启
        with v1_gateway._TASK_LOCK:
            v1_gateway._TASKS.clear()
            v1_gateway._TASK_DB_READY = False
        v1_task_store.init_task_db(self.db_path, v1_gateway._TASKS, limit=1)
        with v1_gateway._TASK_LOCK:
            v1_gateway._TASK_DB_READY = True
            self.assertNotIn("very-old-task", v1_gateway._TASKS)

        # 取消任务重启后仍是 cancelled 且带退款说明
        c_code, c_detail = v1_gateway.get_task_history_detail("cancel-keep")
        self.assertEqual(c_code, 200)
        self.assertEqual(c_detail["task"]["status"], "cancelled")
        self.assertIn("退款", c_detail["task"]["cancel_notice"])

        # 未进入内存的更老任务，历史查询与 /v1 get_task 均可查到
        old_lookup = v1_gateway.list_task_history(task_id="very-old-task")
        self.assertTrue(old_lookup["found"])
        old_v1 = v1_gateway.get_task("very-old-task", "audio")
        self.assertEqual(old_v1["id"], "very-old-task")
        self.assertEqual(old_v1["audio_url"], "https://cdn.example.com/old.mp3")

    def test_06_log_target_mapping_and_http_dispatcher(self):
        """验证失败转日志服务映射（含 Colab 回退管家）及 handle_history_get HTTP 路由分发。"""
        flow_t = task_history.resolve_log_target({"service": "flow2api", "model": "veo-demo", "error": "HTTP 429"})
        self.assertEqual(flow_t["service"], "flow2api")
        self.assertEqual(flow_t["label"], "Flow")
        self.assertFalse(flow_t["is_fallback"])
        self.assertEqual(flow_t["filter_hint"], "veo-demo")

        colab_t = task_history.resolve_log_target({"service": "colab", "model": "colab/ltx-video", "error": "HTTP 503"})
        self.assertEqual(colab_t["service"], "manager")
        self.assertEqual(colab_t["label"], "管家")
        self.assertTrue(colab_t["is_fallback"])

        # HTTP 路由分发测试
        v1_gateway._init_task_db()
        v1_task_store.persist_task(
            self.db_path,
            {
                "id": "dispatch-01",
                "kind": "image",
                "status": "succeeded",
                "model": "imagen-demo",
                "service": "aistudio2api",
                "prompt": "hello",
                "created_at": time.time(),
                "updated_at": time.time(),
            },
        )
        r_list = v1_gateway.handle_history_get("/api/v1-gateway/history", "limit=10")
        self.assertIsNotNone(r_list)
        self.assertEqual(r_list[0], 200)
        self.assertEqual(len(r_list[1]["tasks"]), 1)

        r_detail = v1_gateway.handle_history_get("/api/v1-gateway/history/dispatch-01", "")
        self.assertIsNotNone(r_detail)
        self.assertEqual(r_detail[0], 200)
        self.assertEqual(r_detail[1]["task"]["id"], "dispatch-01")

        r_miss = v1_gateway.handle_history_get("/api/v1-gateway/history/missing-id", "")
        self.assertEqual(r_miss[0], 404)
        self.assertIsNone(v1_gateway.handle_history_get("/api/v1-gateway/other", ""))

    def test_07_frontend_history_js_syntax_and_helpers(self):
        """验证 ui/history.js 语法合法、作用域隔离与纯函数行为。"""
        js_path = BASE_DIR / "ui" / "history.js"
        chk = subprocess.run(["node", "--check", str(js_path)], capture_output=True, text=True)
        self.assertEqual(chk.returncode, 0, msg=chk.stderr)

        node_script = (
            "const fs = require('fs');\n"
            "const vm = require('vm');\n"
            "const sandbox = { window: {}, console, URLSearchParams, Date, Number, String, Boolean, Array, Object, Set };\n"
            "sandbox.globalThis = sandbox.window;\n"
            f"vm.runInNewContext(fs.readFileSync({json.dumps(str(js_path))}, 'utf8'), sandbox);\n"
            "const H = sandbox.window.PrismGateHistory;\n"
            "const qs1 = H._helpers.buildHistoryQuery({ id: 'abc-123', limit: 20 });\n"
            "const qs2 = H._helpers.buildHistoryQuery({ limit: 10, status: 'failed', kind: 'video', before_ts: 1700, before_id: 'x1' });\n"
            "const tab1 = H._helpers.resolveLogTabId({ service: 'flow2api' }, null);\n"
            "const tab2 = H._helpers.resolveLogTabId({ service: 'colab' }, null);\n"
            "const leaked = Object.keys(sandbox).filter(k => !['window','console','URLSearchParams','Date','Number','String','Boolean','Array','Object','Set','globalThis'].includes(k));\n"
            "console.log(JSON.stringify({ hasApi: !!H, qs1, qs2, tab1, tab2, leaked }));\n"
        )
        run = subprocess.run(["node", "-e", node_script], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, msg=run.stderr)
        res = json.loads(run.stdout.strip())
        self.assertTrue(res["hasApi"])
        self.assertEqual(res["qs1"], "id=abc-123")
        self.assertIn("status=failed", res["qs2"])
        self.assertIn("before_ts=1700", res["qs2"])
        self.assertIn("before_id=x1", res["qs2"])
        self.assertEqual(res["tab1"], "flow2api")
        self.assertEqual(res["tab2"], "manager")
        self.assertEqual(res["leaked"], [])


if __name__ == "__main__":
    unittest.main()

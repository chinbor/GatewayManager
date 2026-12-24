import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from core import v1_gateway as g
from core.task_queue import Job, TaskQueue


class QueueTests(unittest.TestCase):
    def test_fairness_priority_and_limits(self):
        q = TaskQueue(4)
        q.model_limit = 1
        q.service_limit = 2
        for tid, client, model, account, priority in [
            ("1", "a", "m1", "x", 0), ("2", "a", "m2", "y", 0),
            ("3", "b", "m2", "z", 0), ("4", "c", "m3", "x", 1),
        ]:
            args = ("image", [("mock", model, {})])
            q.pending[tid] = Job(tid, client, priority, account, args, time.monotonic())
        q.paused = True
        self.assertIsNone(q.take())
        q.paused = False
        self.assertEqual(q.take().task_id, "4")
        self.assertEqual(q.take().task_id, "2")
        self.assertIsNone(q.take())
        q.finish("2")
        self.assertEqual(q.take().task_id, "3")
        q.finish("4")
        self.assertEqual(q.take().task_id, "1")
        self.assertIsNotNone(q.snapshot()["estimated_wait_seconds"])

    def test_same_priority_round_robin(self):
        q = TaskQueue(1)
        for tid, client in enumerate("aaab"):
            q.pending[tid] = Job(tid, client, 0, "", ("image", [("s", "m", {})]), time.monotonic())
        self.assertEqual(q.take().client, "a")
        q.finish(0)
        self.assertEqual(q.take().client, "b")

    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.multiple(g, _TASK_DB_PATH=str(Path(tmp)/"tasks.db"), _TASKS={},
                                        _TASK_DB_READY=False, _QUEUE=TaskQueue(2), _DIRTY={},
                                        _DB_HEALTH={"ready": False, "errors": 0}))
        self.enterContext(patch.object(g.model_health, "observe_outcome"))
        g._init_task_db()

    def run_image(self, fake):
        g._TASKS["id"] = dict(id="id", kind="image", status="queued", created_at=time.time())
        params = dict(prompt="x", images=[], aspect_ratio="", duration=0, video_media_id="",
                      keep_url=False, max_audios=0, n=3)
        with patch.object(g, "_execute", side_effect=fake) as upstream:
            g._run_task("id", "image", [("mock", "m", {})], params, [], lambda _: "")
        return upstream.call_count, g.get_task("id", "image")

    def test_cancel_stops_topups(self):
        def fake(*args, **kw):
            g.cancel_task("id")
            return dict(ok=True, images=["one"])
        count, result = self.run_image(fake)
        self.assertEqual((count, result["status"], result["cancel_scope"]), (1, "cancelled", "local"))

    def test_timeout_drops_late_success_even_without_polling(self):
        def fake(*args, **kw):
            g._TASKS["id"]["started_at"] -= g._TASK_TIMEOUT_SEC + 1
            return dict(ok=True, images=["one"])
        count, result = self.run_image(fake)
        self.assertEqual((count, result["status"]), (1, "failed"))
        self.assertTrue(result["outcome_unknown"])

    def test_rate_limit_backoff_bounded(self):
        with patch.object(g._WAKE, "wait_for") as wait:
            count, result = self.run_image(lambda *a, **kw: dict(ok=False, status=429))
        self.assertEqual((count, result["status"]), (3, "failed"))
        self.assertEqual([c.kwargs["timeout"] for c in wait.call_args_list], [1, 2])

    def test_db_failure_stops_submission(self):
        with patch.object(g.v1_task_store, "persist_task", side_effect=OSError), self.assertLogs(level="ERROR"):
            count, result = self.run_image(lambda *a, **kw: dict(ok=True))
        self.assertEqual((count, result["status"]), (0, "failed"))
        self.assertFalse(g.queue_state()["database"]["ready"])

    def test_cannot_enqueue_if_db_down(self):
        with patch.object(g, "resolve_model_candidates", return_value=[("s", "m", {})]), \
             patch.object(g.v1_task_store, "persist_task", side_effect=OSError), self.assertLogs(level="ERROR"):
            result = g.create_task("image", {"model":"m","prompt":"x"}, [], lambda _: "")
        self.assertEqual(result["status"], 503)
        self.assertFalse(g._TASKS)

    def test_poll_rate_limit_cannot_start_new_generation(self):
        count, result = self.run_image(lambda *a, **kw: dict(ok=False, status=429, outcome_unknown=True))
        self.assertEqual(count, 1)
        self.assertTrue(result["outcome_unknown"])

    def test_rate_limit_keeps_method(self):
        t = g.model_tester
        for method in ("GET", "POST"):
            with patch.object(t, "_http_json", side_effect=t._LocalHttpError(429, "busy", "", method)):
                result = t._run_model_test(
                    dict(service_id="s", model="m", prompt="x", protocol="gemini_native"),
                    [dict(id="s", port=1)], lambda _: "")
            self.assertEqual(result["status"], 429)
            self.assertEqual(result["outcome_unknown"], method == "GET")

    def test_daily_backup(self):
        db = Path(g._TASK_DB_PATH).parent / "databases" / "v1-tasks.db"
        db.parent.mkdir()
        g.v1_task_store.init_task_db(str(db), {})
        g.v1_task_store.persist_task(str(db), {"id":"one","kind":"video","status":"succeeded"})
        g.layout.daily_db_backup(db)
        g.layout.daily_db_backup(db)
        copies = list((db.parent.parent / "backups").glob("*.db"))
        self.assertEqual(len(copies), 1)
        self.assertEqual(g.v1_task_store.get_task_by_id(str(copies[0]), "one")["status"], "succeeded")

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

DEFAULT_SWEEP_TARGETS: list[dict[str, str]] = [
    {"id": "aistudio2api", "model": "gemini-4-neon", "prompt": "请只回复 TEST_OK。"},
    {"id": "aistudio2api", "model": "gemini-nano-banana-3", "prompt": "minimal watercolor icon of a tiny coffee cup"},
    {"id": "aistudio2api", "model": "gemini-3.8-flash-tts", "prompt": "你好，这是语音合成测试。"},
    {"id": "gemini2api", "model": "gemini-3.5-flash-lite", "prompt": "请只回复 TEST_OK。"},
    {"id": "gemini2api", "model": "gemini-3.1-flash-image", "prompt": "minimal watercolor icon of a tiny book"},
    {"id": "gemini2api", "model": "gemini-music", "prompt": "soft acoustic guitar lo-fi instrumental, calm mood"},
    {"id": "flow2api", "model": "nano-banana-3", "prompt": "watercolor illustration of a quiet London street"},
    {"id": "flow2api", "model": "omni-1.2-flash", "prompt": "gentle rain over a cozy window, subtle motion"},
    {"id": "flowmusic2api", "model": "lyria-4", "prompt": "soft piano and rain lo-fi instrumental, calm mood"},
    {"id": "muse2api", "model": "muse-spark", "prompt": "请只回复 TEST_OK。"},
    {"id": "muse2api", "model": "muse-image-2.0", "prompt": "minimalist watercolor sketch of an umbrella"},
    {"id": "muse2api", "model": "muse-video-2.0", "prompt": "gentle rain over a cozy London bookshop window"},
]


class HealthSweepRunner:
    def __init__(self, interval_sec: float = 6.0) -> None:
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self.interval_sec = interval_sec
        self._state: dict[str, Any] = {
            "running": False,
            "done": 0,
            "total": 0,
            "passed": 0,
            "failed": 0,
            "current": "",
            "started_at": "",
            "finished_at": "",
            "results": [],
        }

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                **self._state,
                "results": list(self._state["results"]),
            }

    def stop(self) -> tuple[bool, str]:
        with self._lock:
            if not self._state["running"]:
                return False, "当前没有运行中的体检任务"
            self._stop_event.set()
            return True, "已发送停止信号，当前项完成后将中止"

    def start(
        self,
        run_test_fn: Callable[[dict[str, Any]], dict[str, Any]],
        runtime_cache: dict[str, dict[str, Any]],
        targets: list[dict[str, str]] | None = None,
        interval_sec: float | None = None,
        on_progress: Callable[[], Any] | None = None,
    ) -> tuple[bool, str]:
        with self._lock:
            if self._state["running"]:
                return False, "低速体检正在进行中，请等待完成或先停止"
            plan = list(targets or DEFAULT_SWEEP_TARGETS)
            active_plan = [t for t in plan if (runtime_cache.get(t["id"]) or {}).get("running")]
            if not active_plan:
                return False, "当前没有运行中的网关，无法执行体检"

            self._stop_event.clear()
            delay = self.interval_sec if interval_sec is None else max(0.0, float(interval_sec))
            self._state = {
                "running": True,
                "done": 0,
                "total": len(active_plan),
                "passed": 0,
                "failed": 0,
                "current": "",
                "started_at": time.strftime("%H:%M:%S"),
                "finished_at": "",
                "results": [],
            }

            def _worker() -> None:
                try:
                    for idx, item in enumerate(active_plan):
                        if self._stop_event.is_set():
                            break
                        label = f"{item['id']}/{item['model']}"
                        with self._lock:
                            self._state["current"] = label
                        if on_progress:
                            on_progress()

                        res = run_test_fn(item)
                        ok = bool(res.get("ok"))
                        entry = {
                            "id": item["id"],
                            "model": item["model"],
                            "ok": ok,
                            "elapsed_sec": res.get("elapsed_sec", 0),
                            "error": "" if ok else str(res.get("error") or "失败")[:160],
                        }
                        with self._lock:
                            self._state["done"] += 1
                            if ok:
                                self._state["passed"] += 1
                            else:
                                self._state["failed"] += 1
                            self._state["results"].append(entry)
                        if on_progress:
                            on_progress()

                        if idx < len(active_plan) - 1 and not self._stop_event.is_set() and delay > 0:
                            self._stop_event.wait(delay)
                finally:
                    with self._lock:
                        self._state["running"] = False
                        self._state["current"] = ""
                        self._state["finished_at"] = time.strftime("%H:%M:%S")
                    if on_progress:
                        on_progress()

            self._thread = threading.Thread(target=_worker, name="health-sweep-runner", daemon=True)
            self._thread.start()
            return True, f"已启动低速代表模型体检（共 {len(active_plan)} 项，间隔 {delay:.0f} 秒）"

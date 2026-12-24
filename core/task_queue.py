"""有界调度。所有操作由调用方在任务锁内执行，不把等待中的任务塞入线程池。"""
from collections import deque
from dataclasses import dataclass
import os
import time


def limit(key, default):
    return max(1, int(os.environ.get(key) or default))


@dataclass
class Job:
    task_id: str
    client: str
    priority: int
    account: str
    args: tuple
    submitted: float
    started: float = 0

    @property
    def route(self):
        return self.args[1][0][:2]


class TaskQueue:
    def __init__(self, workers):
        self.workers = workers
        self.capacity = limit("GM_V1_MAX_PENDING", 64)
        self.service_limit = limit("GM_V1_GATEWAY_CONCURRENT", workers)
        self.model_limit = limit("GM_V1_MODEL_CONCURRENT", workers)
        self.account_limit = limit("GM_V1_ACCOUNT_CONCURRENT", 1)
        self.flow_limit = limit("GM_V1_FLOW_CONCURRENT", 1)
        self.pending = {}
        self.running = {}
        self.routes = {}
        self.served = {}
        self.turn = 0
        self.paused = False
        self.durations = deque(maxlen=30)

    def available(self, service, model, account):
        routes = list(self.routes.values())
        cap = min(self.service_limit, self.flow_limit) if service == "flow2api" else self.service_limit
        return (sum(s == service for s, m, a in routes) < cap
                and sum((s, m) == (service, model) for s, m, a in routes) < self.model_limit
                and (not account or sum(a == account for s, m, a in routes) < self.account_limit))

    def take(self):
        if self.paused or len(self.running) >= self.workers:
            return None
        now = time.monotonic()
        ready = (j for j in self.pending.values() if self.available(*j.route, j.account))
        # 同优先级按客户端轮转；每等待一分钟提升一级，避免低优先级饥饿。
        job = min(ready, default=None, key=lambda j: (
            -j.priority - int((now - j.submitted) // 60),
            self.served.get(j.client, 0), j.submitted))
        if job:
            self.pending.pop(job.task_id)
            self.running[job.task_id] = job
            self.routes[job.task_id] = (*job.route, job.account)
            job.started = now
            self.turn += 1
            self.served[job.client] = self.turn
        return job

    def finish(self, tid):
        job = self.running.pop(tid)
        self.routes.pop(tid, None)
        self.durations.append(time.monotonic() - job.started)
        clients = {j.client for j in self.pending.values()} | {j.client for j in self.running.values()}
        self.served = {c: t for c, t in self.served.items() if c in clients}

    def snapshot(self):
        count = len(self.pending)
        avg = sum(self.durations) / len(self.durations) if self.durations else None
        return dict(paused=self.paused, queued=count, running=len(self.running),
                    capacity=self.capacity, workers=self.workers,
                    estimated_wait_seconds=(None if self.paused or avg is None else
                                            round(avg * ((count + len(self.running)) // self.workers), 1)))

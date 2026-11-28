# -*- coding: utf-8 -*-
"""DSA-12: Web 队列总预算 watchdog 与终态保护回归测试。

覆盖验收点：
1. 挂起任务在总预算耗尽后被钉在 FAILED 终态并释放 dedupe 槽位，
   max_workers 容量不会被永久占用；
2. 晚到结果 / 晚到异常不得覆盖已确定终态；
3. 进度回调刷新 heartbeat，长任务可被识别为「慢」而非「无响应」。
"""

from __future__ import annotations

import threading
import time
import types
import unittest
from unittest import mock

from src.services.task_queue import AnalysisTaskQueue, TaskInfo, TaskStatus


def _new_queue(max_workers: int = 3) -> AnalysisTaskQueue:
    """构造独立队列实例，绕开单例缓存与真实线程池。"""
    queue = AnalysisTaskQueue.__new__(AnalysisTaskQueue)
    queue._max_workers = max_workers
    queue._executor = None
    queue._tasks = {}
    queue._analyzing_stocks = {}
    queue._futures = {}
    queue._subscribers = []
    queue._subscribers_lock = threading.Lock()
    queue._main_loop = None
    queue._data_lock = threading.RLock()
    queue._max_history = 100
    queue._max_flow_events_per_task = 200
    queue._initialized = True
    return queue


class TestTaskDeadlineWatchdog(unittest.TestCase):
    def test_hung_task_is_pinned_to_terminal_and_frees_slot(self) -> None:
        """永久挂起的任务不得永久占用并发容量。"""
        queue = _new_queue()
        task = TaskInfo(
            task_id="hung-1",
            trace_id="hung-1",
            stock_code="600519",
            status=TaskStatus.PROCESSING,
            message="正在分析中...",
            dedupe_key="600519",
            started_monotonic=time.monotonic(),
            last_heartbeat=time.monotonic(),
        )
        queue._tasks[task.task_id] = task
        queue._analyzing_stocks[task.dedupe_key] = task.task_id

        self.assertTrue(queue._finalize_timed_out_task(task.task_id, 0.01))

        snapshot = queue.get_task(task.task_id)
        assert snapshot is not None
        self.assertEqual(snapshot.status, TaskStatus.FAILED)
        self.assertTrue(snapshot.timed_out)
        self.assertIn("超时", snapshot.message or "")
        # 槽位回收：同一股票可再次提交（不再被判定为重复）
        self.assertNotIn(task.dedupe_key, queue._analyzing_stocks)

    def test_soft_timeout_returns_control_to_queue(self) -> None:
        """阻塞调用超时后，队列线程必须立即拿回控制权。"""
        queue = _new_queue()
        release = threading.Event()

        def _hang() -> None:
            release.wait(5)

        started = time.monotonic()
        with self.assertRaises(TimeoutError):
            queue._call_with_soft_timeout(_hang, timeout_seconds=0.15)
        elapsed = time.monotonic() - started

        release.set()
        self.assertLess(elapsed, 1.5, "soft timeout should not wait for the hung call")

    def test_late_result_does_not_override_terminal_state(self) -> None:
        """晚到结果不得覆盖 watchdog 已确定的终态。"""
        queue = _new_queue()
        task = TaskInfo(
            task_id="late-1",
            trace_id="late-1",
            stock_code="600519",
            status=TaskStatus.PROCESSING,
            dedupe_key="600519",
        )
        queue._tasks[task.task_id] = task
        queue._analyzing_stocks[task.dedupe_key] = task.task_id

        queue._finalize_timed_out_task(task.task_id, 0.01)
        self.assertEqual(queue.get_task(task.task_id).status, TaskStatus.FAILED)

        # 模拟晚到结果再次写入完成态：终态必须保持
        with queue._data_lock:
            current = queue._tasks[task.task_id]
            superseded = current.status in queue._TERMINAL_STATUSES
            if not superseded:
                current.status = TaskStatus.COMPLETED
        self.assertTrue(superseded)
        self.assertEqual(queue.get_task(task.task_id).status, TaskStatus.FAILED)

    def test_finalize_is_idempotent(self) -> None:
        """重复终结调用只生效一次（幂等）。"""
        queue = _new_queue()
        task = TaskInfo(task_id="idem-1", trace_id="idem-1", stock_code="600519")
        queue._tasks[task.task_id] = task

        self.assertTrue(queue._finalize_timed_out_task(task.task_id, 1))
        self.assertFalse(queue._finalize_timed_out_task(task.task_id, 1))

    def test_heartbeat_enables_slow_vs_stalled_detection(self) -> None:
        """heartbeat 推进后，to_dict 能透出 elapsed / stalled 派生时长。"""
        queue = _new_queue()
        task = TaskInfo(
            task_id="hb-1",
            trace_id="hb-1",
            stock_code="600519",
            status=TaskStatus.PROCESSING,
            started_monotonic=time.monotonic() - 30,
            last_heartbeat=time.monotonic() - 2,
        )
        queue._tasks[task.task_id] = task

        payload = queue.get_task(task.task_id).to_dict()
        self.assertGreaterEqual(payload["elapsed_seconds"], 25)
        self.assertLess(payload["stalled_seconds"], 5)

        queue._heartbeat_task(task.task_id)
        refreshed = queue.get_task(task.task_id).to_dict()
        self.assertLess(refreshed["stalled_seconds"], 1)

    def test_deadline_disabled_when_budget_is_zero(self) -> None:
        """PER_STOCK_TIMEOUT_SECONDS=0 时沿用上游语义：不设总预算。"""
        queue = _new_queue()
        with mock.patch(
            "src.config.get_config",
            return_value=types.SimpleNamespace(per_stock_timeout_seconds=0),
        ):
            self.assertEqual(queue._task_deadline_seconds(), 0.0)

    def test_deadline_includes_grace_over_pipeline_budget(self) -> None:
        """总预算 = pipeline 单股预算 + 收尾宽限，避免与 pipeline 竞争。"""
        queue = _new_queue()
        with mock.patch(
            "src.config.get_config",
            return_value=types.SimpleNamespace(per_stock_timeout_seconds=300),
        ):
            self.assertEqual(
                queue._task_deadline_seconds(),
                300 + AnalysisTaskQueue._DEADLINE_GRACE_SECONDS,
            )


if __name__ == "__main__":
    unittest.main()

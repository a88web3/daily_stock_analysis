# -*- coding: utf-8 -*-
"""DSA-22: 智能选股任务重启后的状态恢复与异常提示。

真实证据（2026-11-28）：旧实例 10:34 对 task 16d53c5c... 连续 200，重启后
同一 task 返回裸 404；`screening_runs` 只在成功后落库，飞行中任务重启即蒸发，
用户既不知道任务发生了什么，也拿不到任何终态。

修复三层：
1. `screening_task_ledger` 表：提交即落库，进度/终态随写回；
2. 状态端点：内存队列 miss 时查台账——running/interrupted/failed 返回
   可诊断 failed 终态，completed 且有 run_id 时直接从 screening_runs
   恢复完整结果；
3. app 启动钩子：上个进程遗留的 running 行一次性标记 interrupted。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

from api.v1.endpoints import screening as ep
from src.services.task_queue import TaskStatus as QueueTaskStatus
from src.storage import DatabaseManager


@pytest.fixture()
def db():
    DatabaseManager.reset_instance()
    instance = DatabaseManager(db_url="sqlite:///:memory:")
    yield instance
    DatabaseManager.reset_instance()


# ---------------------------------------------------------------------------
# 存储层
# ---------------------------------------------------------------------------

def test_ledger_records_start_and_terminal_states(db):
    task_id = uuid.uuid4().hex
    assert db.record_screening_task_start(task_id=task_id, strategy="dual_low", market="cn")
    row = db.get_screening_task_ledger(task_id)
    assert row["status"] == "running"
    assert row["progress"] == 0

    db.update_screening_task_ledger(task_id, progress=66, message="正在执行 LLM 候选重排")
    row = db.get_screening_task_ledger(task_id)
    assert row["progress"] == 66
    assert row["message"] == "正在执行 LLM 候选重排"
    assert row["status"] == "running"  # progress alone never terminal

    db.update_screening_task_ledger(
        task_id, status="completed", progress=100, run_id="run-1", finished=True,
    )
    row = db.get_screening_task_ledger(task_id)
    assert row["status"] == "completed"
    assert row["run_id"] == "run-1"
    assert row["finished_at"]


def test_start_is_idempotent(db):
    task_id = "dup-task"
    assert db.record_screening_task_start(task_id=task_id, strategy="s", market="cn")
    db.update_screening_task_ledger(task_id, progress=50)
    assert db.record_screening_task_start(task_id=task_id, strategy="s", market="cn")
    # re-insert must not reset progress
    assert db.get_screening_task_ledger(task_id)["progress"] == 50


def test_mark_interrupted_only_touches_running(db):
    db.record_screening_task_start(task_id="t-run", strategy="s", market="cn")
    db.record_screening_task_start(task_id="t-done", strategy="s", market="cn")
    db.update_screening_task_ledger("t-done", status="completed", finished=True)

    marked = db.mark_interrupted_screening_tasks()
    assert marked == 1
    assert db.get_screening_task_ledger("t-run")["status"] == "interrupted"
    assert "重启" in (db.get_screening_task_ledger("t-run")["error"] or "")
    assert db.get_screening_task_ledger("t-done")["status"] == "completed"

    # idempotent: second call marks nothing
    assert db.mark_interrupted_screening_tasks() == 0


def test_ledger_methods_fail_open_on_broken_db():
    class Broken:
        def record_screening_task_start(self, **kwargs):
            raise RuntimeError("db down")

        def update_screening_task_ledger(self, *a, **k):
            raise RuntimeError("db down")

        def get_screening_task_ledger(self, task_id):
            raise RuntimeError("db down")

        def mark_interrupted_screening_tasks(self):
            raise RuntimeError("db down")

    broken = Broken()
    assert ep._ledger_call(broken, "record_screening_task_start", task_id="x") is None
    assert ep._ledger_call(broken, "update_screening_task_ledger", "x") is None
    assert ep._ledger_call(broken, "get_screening_task_ledger", "x") is None
    # 非 DB（MagicMock/依赖占位）也不得抛
    assert ep._ledger_call(object(), "get_screening_task_ledger", "x") is None


# ---------------------------------------------------------------------------
# 端点行为
# ---------------------------------------------------------------------------

def _request_stub():
    return SimpleNamespace(headers={}, client=SimpleNamespace(host="test"))


def test_status_returns_interrupted_after_restart(db):
    """内存 miss + 台账 running（重启钩子已标记 interrupted）→ failed 终态。"""
    task_id = "lost-task"
    db.record_screening_task_start(task_id=task_id, strategy="dual_low", market="cn")
    db.mark_interrupted_screening_tasks()  # 启动钩子

    fake_queue = MagicMock()
    fake_queue.get_task.return_value = None
    with patch("api.v1.endpoints.screening.get_task_queue", return_value=fake_queue):
        payload = ep.screening_screen_task_status(task_id, db_manager=db)

    assert payload.status == "failed"
    assert "重启" in (payload.error or "")
    assert payload.task_id == task_id


def test_status_recovers_completed_result_from_runs(db):
    """重启后 completed 任务：从 screening_runs 直接恢复完整结果。"""
    task_id = "done-task"
    run_id = "run-xyz"
    db.record_screening_task_start(task_id=task_id, strategy="dual_low", market="cn")
    db.save_screening_run({
        "run_id": run_id,
        "strategy": "dual_low",
        "market": "cn",
        "candidate_count": 3,
        "candidates": [{"code": "600519"}],
    })
    db.update_screening_task_ledger(
        task_id, status="completed", progress=100, run_id=run_id, finished=True,
    )

    fake_queue = MagicMock()
    fake_queue.get_task.return_value = None
    with patch("api.v1.endpoints.screening.get_task_queue", return_value=fake_queue):
        payload = ep.screening_screen_task_status(task_id, db_manager=db)

    assert payload.status == "completed"
    assert payload.result["run_id"] == run_id
    assert payload.result["candidate_count"] == 3


def test_status_still_404_for_unknown_task(db):
    fake_queue = MagicMock()
    fake_queue.get_task.return_value = None
    with patch("api.v1.endpoints.screening.get_task_queue", return_value=fake_queue):
        with pytest.raises(HTTPException) as excinfo:
            ep.screening_screen_task_status("never-existed", db_manager=db)
    assert excinfo.value.status_code == 404
    assert excinfo.value.detail["error"] == "screening_screen_task_not_found"


def test_start_task_writes_ledger_and_terminal_updates(db):
    """提交即落台账；screen 完成/失败都会写终态（异常 re-raise 不吞）。"""
    config = MagicMock()
    fake_queue = MagicMock()
    captured = {}

    def capture_submit(run_task, **kwargs):
        captured["run_task"] = run_task
        return SimpleNamespace(
            task_id="ledger-task", trace_id="ledger-task",
            status=QueueTaskStatus.PENDING,
            message="选股任务已提交",
        )

    fake_queue.submit_background_task.side_effect = capture_submit

    with (
        patch("api.v1.endpoints.screening.get_task_queue", return_value=fake_queue),
        patch("api.v1.endpoints.screening.uuid.uuid4", return_value=SimpleNamespace(hex="ledger-task")),
    ):
        payload = ep.screening_start_screen_task(
            ep.ScreeningScreenRequest(market="cn", strategy="dual_low", max_results=3, variant_seed=""),
            http_request=_request_stub(),
            config=config,
            db_manager=db,
        )

    assert payload.task_id == "ledger-task"
    row = db.get_screening_task_ledger("ledger-task")
    assert row is not None and row["status"] == "running"

    # 成功路径
    with patch.object(
        ep.ScreeningService, "screen",
        return_value={"candidate_count": 2, "run_id": "run-ok"},
    ):
        result = captured["run_task"]()
    assert result["run_id"] == "run-ok"
    row = db.get_screening_task_ledger("ledger-task")
    assert row["status"] == "completed"
    assert row["run_id"] == "run-ok"

    # 失败路径：重新提交一个，screen 抛错 → ledger failed + 异常传播
    db.record_screening_task_start(task_id="ledger-task-2", strategy="s", market="cn")
    with patch.object(ep.ScreeningService, "screen", side_effect=RuntimeError("snapshot failed")):
        run_task_2 = None

        def cap2(run_task, **kwargs):
            nonlocal run_task_2
            run_task_2 = run_task
            return SimpleNamespace(
                task_id="ledger-task-2", trace_id="ledger-task-2",
                status=QueueTaskStatus.PENDING, message="m",
            )

        fake_queue.submit_background_task.side_effect = cap2
        with (
            patch("api.v1.endpoints.screening.get_task_queue", return_value=fake_queue),
            patch("api.v1.endpoints.screening.uuid.uuid4", return_value=SimpleNamespace(hex="ledger-task-2")),
        ):
            ep.screening_start_screen_task(
                ep.ScreeningScreenRequest(market="cn", strategy="s", max_results=3, variant_seed=""),
                http_request=_request_stub(), config=config, db_manager=db,
            )
        import pytest as _pytest
        with _pytest.raises(RuntimeError, match="snapshot failed"):
            run_task_2()

    row2 = db.get_screening_task_ledger("ledger-task-2")
    assert row2["status"] == "failed"
    assert "snapshot failed" in (row2["error"] or "")


def test_status_in_memory_task_unaffected_by_ledger(db):
    """队列里仍有任务时，保持原行为，不被台账干扰。"""
    task = SimpleNamespace(
        task_id="live-task", trace_id="live-task",
        status=QueueTaskStatus.PROCESSING,
        progress=40, message="执行中", error=None, result=None,
        report_type="screening_screen",
    )
    fake_queue = MagicMock()
    fake_queue.get_task.return_value = task
    with patch("api.v1.endpoints.screening.get_task_queue", return_value=fake_queue):
        payload = ep.screening_screen_task_status("live-task", db_manager=db)
    assert payload.status == "processing"
    assert payload.progress == 40

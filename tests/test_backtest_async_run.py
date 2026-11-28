# -*- coding: utf-8 -*-
"""DSA-25: /api/v1/backtest/run must not block the HTTP request.

Live evidence (2026-11-28 巡检): a single-code force backtest ran ~150s
synchronously; the frontend axios timeout is 30s, so the UI showed a false
"回测失败" while the work actually completed and wrote 6 result rows.

Contract after fix:
- POST /run returns 202 + task_id immediately (validation still 400-sync);
- GET /run/{task_id} exposes pending/processing/completed/failed and the
  final BacktestRunResponse payload;
- unknown/foreign task ids stay 404.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

from api.v1.endpoints import backtest as bt
from api.v1.schemas.backtest import BacktestRunRequest
from src.services.task_queue import TaskStatus as QueueTaskStatus

_FAKE_STATS = {
    "processed": 6,
    "saved": 6,
    "completed": 0,
    "insufficient": 6,
    "errors": 0,
    "applied_eval_window_days": 10,
    "message": "no completed evaluations",
    "diagnostics": {"code": "600519"},
}


def _fake_queue():
    queue = MagicMock()
    captured = {}

    def submit(run_task, **kwargs):
        captured["run_task"] = run_task
        captured["kwargs"] = kwargs
        return SimpleNamespace(
            task_id="bt-task-1",
            trace_id="bt-task-1",
            status=QueueTaskStatus.PENDING,
            message="回测任务已提交",
        )

    queue.submit_background_task.side_effect = submit
    return queue, captured


def test_run_returns_202_acceptance_without_executing():
    queue, captured = _fake_queue()
    with patch("api.v1.endpoints.backtest.get_task_queue", return_value=queue):
        accepted = bt.run_backtest(
            BacktestRunRequest(code="600519", force=True, min_age_days=0, limit=10),
            db_manager=MagicMock(),
        )

    assert accepted.task_id == "bt-task-1"
    assert accepted.status == "pending"
    # Nothing executed synchronously yet.
    assert "run_task" in captured
    assert captured["kwargs"]["report_type"] == "backtest_run"
    assert captured["kwargs"]["stock_code"] == "backtest_run"


def test_background_task_executes_service_and_progress():
    queue, captured = _fake_queue()
    with (
        patch("api.v1.endpoints.backtest.get_task_queue", return_value=queue),
        patch("api.v1.endpoints.backtest.uuid.uuid4", return_value=SimpleNamespace(hex="bt-task-1")),
    ):
        bt.run_backtest(BacktestRunRequest(code="600519"), db_manager=MagicMock())

    with patch.object(bt.BacktestService, "run_backtest", return_value=dict(_FAKE_STATS)) as run_mock:
        stats = captured["run_task"]()

    assert stats["saved"] == 6
    run_mock.assert_called_once()
    queue.update_task_progress.assert_any_call("bt-task-1", 10, "正在执行回测评估")
    queue.update_task_progress.assert_any_call("bt-task-1", 95, "回测完成，正在整理统计")


def test_invalid_date_range_still_fails_synchronously():
    from datetime import date
    from fastapi import HTTPException

    queue, _ = _fake_queue()
    with patch("api.v1.endpoints.backtest.get_task_queue", return_value=queue):
        with pytest.raises(HTTPException) as excinfo:
            bt.run_backtest(
                BacktestRunRequest(
                    analysis_date_from=date(2026, 11, 20),
                    analysis_date_to=date(2026, 11, 1),
                ),
                db_manager=MagicMock(),
            )
    assert excinfo.value.status_code == 400
    assert excinfo.value.detail["error"] == "invalid_params"
    queue.submit_background_task.assert_not_called()


def _completed_task(result=None, status=QueueTaskStatus.COMPLETED):
    return SimpleNamespace(
        task_id="bt-task-1",
        trace_id="bt-task-1",
        status=status,
        progress=100,
        message="任务执行完成",
        error=None,
        result=result,
        report_type="backtest_run",
    )


def test_status_completed_returns_typed_result():
    queue = MagicMock()
    queue.get_task.return_value = _completed_task(result=dict(_FAKE_STATS))
    with patch("api.v1.endpoints.backtest.get_task_queue", return_value=queue):
        payload = bt.get_backtest_run_status("bt-task-1")

    assert payload.status == "completed"
    assert payload.result.saved == 6
    assert payload.result.applied_eval_window_days == 10


def test_status_processing_has_no_result():
    queue = MagicMock()
    queue.get_task.return_value = _completed_task(
        result=None, status=QueueTaskStatus.PROCESSING,
    )
    queue.get_task.return_value.progress = 10
    with patch("api.v1.endpoints.backtest.get_task_queue", return_value=queue):
        payload = bt.get_backtest_run_status("bt-task-1")

    assert payload.status == "processing"
    assert payload.result is None
    assert payload.progress == 10


def test_status_failed_surfaces_error():
    task = _completed_task(result=None, status=QueueTaskStatus.FAILED)
    task.error = "all sources failed"
    queue = MagicMock()
    queue.get_task.return_value = task
    with patch("api.v1.endpoints.backtest.get_task_queue", return_value=queue):
        payload = bt.get_backtest_run_status("bt-task-1")
    assert payload.status == "failed"
    assert "all sources failed" in payload.error


def test_status_rejects_foreign_and_missing_tasks():
    for value in (None, SimpleNamespace(
        task_id="x", trace_id="x", status=QueueTaskStatus.COMPLETED,
        progress=100, message="", error=None, result=None,
        report_type="screening_screen",
    )):
        queue = MagicMock()
        queue.get_task.return_value = value
        with patch("api.v1.endpoints.backtest.get_task_queue", return_value=queue):
            with pytest.raises(HTTPException) as excinfo:
                bt.get_backtest_run_status("unknown-id")
        assert excinfo.value.status_code == 404
        assert excinfo.value.detail["error"] == "backtest_run_task_not_found"


def test_status_tolerates_malformed_result_payload():
    task = _completed_task(result={"unexpected": "shape"})
    queue = MagicMock()
    queue.get_task.return_value = task
    with patch("api.v1.endpoints.backtest.get_task_queue", return_value=queue):
        payload = bt.get_backtest_run_status("bt-task-1")
    # 结果契约漂移不得 500：降级为 completed + 可诊断 error。
    assert payload.status == "completed"
    assert payload.result is None
    assert "解析失败" in (payload.error or "")

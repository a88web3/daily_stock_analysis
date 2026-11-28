# -*- coding: utf-8 -*-
"""Stock screening routes."""

from __future__ import annotations

import uuid
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field, field_validator

from api.deps import get_config_dep, get_database_manager, get_system_config_service
from api.v1.errors import api_error
from src.config import Config
from src.services.screening.config import Config as ScreeningRuntimeConfig
from src.services.screening.filter import check_hard_filters, validate_check_snapshot
from src.services.screening.strategy import load_all_strategies
from src.services.screening_service import ScreeningService, _ensure_screening_enabled
from src.services.system_config_service import ConfigConflictError, SystemConfigService
from src.services.task_queue import TaskStatus as QueueTaskStatus
from src.services.task_queue import get_task_queue
from src.storage import DatabaseManager

router = APIRouter()


class ScreeningScreenRequest(BaseModel):
    market: str = Field("cn", min_length=1, max_length=16)
    strategy: str = Field("dual_low", min_length=1, max_length=64)
    max_results: int = Field(20, ge=1, le=100)
    variant_seed: str = Field("", max_length=128)


class ScreeningCheckRequest(BaseModel):
    market: Literal["cn", "us"] = "cn"
    strategy: str = Field("dual_low", min_length=1, max_length=64)
    snapshot: Dict[str, Any] = Field(description="One supplied row; no live data is fetched")

    @field_validator("snapshot", mode="before")
    @classmethod
    def validate_snapshot(cls, value: Any) -> Dict[str, Any]:
        try:
            return validate_check_snapshot(value)
        except ValueError as exc:
            raise api_error(422, "screening_invalid_snapshot", str(exc)) from exc


class ScreeningConditionCheck(BaseModel):
    filter: str
    field: str
    source_field: Optional[str]
    threshold: Any
    current_value: Any
    status: Literal["pass", "fail", "missing"]
    passed: Optional[bool]
    missing_reason: Optional[str]


class ScreeningCheckResponse(BaseModel):
    strategy: str
    strategy_version: str
    market: Literal["cn", "us"]
    provenance: Literal["supplied_snapshot"] = "supplied_snapshot"
    passed: bool
    checks: List[ScreeningConditionCheck]


class ScreeningStrategyResponse(BaseModel):
    id: str
    name: str = ""
    title: str = ""
    description: str = ""
    category: str = ""
    tag: str = ""
    tags: List[str] = Field(default_factory=list)
    market_scope: List[str] = Field(default_factory=list)
    market: str = ""
    analysis_skills: List[str] = Field(default_factory=list)


class ScreeningScreenAccepted(BaseModel):
    task_id: str
    trace_id: str
    status: str = "pending"
    message: str
    strategy: str
    market: str
    max_results: int


class ScreeningScreenTaskStatus(BaseModel):
    task_id: str
    trace_id: Optional[str] = None
    status: str
    progress: int = 0
    message: Optional[str] = None
    error: Optional[str] = None
    result: Optional[Dict[str, Any]] = None


def _service(config: Config, db_manager: Any = None) -> ScreeningService:
    usable_db = db_manager if callable(getattr(db_manager, "save_screening_run", None)) else None
    return ScreeningService(config=config, db_manager=usable_db)


def _ledger_call(db_manager: Any, method_name: str, *args, **kwargs) -> Any:
    """Best-effort screening task ledger write (DSA-22).

    The ledger is restart diagnostics, not a product dependency: stub DBs in
    tests and older managers may not expose these methods, and any failure must
    never affect the screening flow itself.
    """
    method = getattr(db_manager, method_name, None)
    if not callable(method):
        return None
    try:
        return method(*args, **kwargs)
    except Exception:  # noqa: BLE001 - ledger is fail-open by design.
        return None


def _screening_task_not_found(task_id: str) -> HTTPException:
    return api_error(
        404,
        "screening_screen_task_not_found",
        f"选股任务 {task_id} 不存在或已过期",
    )


@router.get("/status")
def screening_status(config: Config = Depends(get_config_dep)) -> Dict[str, Any]:
    return _service(config).status()


@router.get("/strategies")
def screening_strategies(
    request: Request,
    config: Config = Depends(get_config_dep),
) -> Dict[str, Any]:
    return _service(config).strategies()


@router.get("/hotspots")
def screening_hotspots(
    provider: str = Query("", max_length=32),
    top: int = Query(12, ge=1, le=50),
    refresh: bool = Query(False),
    include_details: bool = Query(False),
    config: Config = Depends(get_config_dep),
) -> Dict[str, Any]:
    refresh_value = refresh if isinstance(refresh, bool) else bool(getattr(refresh, "default", False))
    include_details_value = (
        include_details
        if isinstance(include_details, bool)
        else bool(getattr(include_details, "default", False))
    )
    return _service(config).hotspots(
        provider=provider,
        top=top,
        refresh=refresh_value,
        include_details=include_details_value,
    )


@router.get("/hotspots/{topic:path}")
def screening_hotspot_detail(
    topic: str,
    provider: str = Query("", max_length=32),
    refresh: bool = Query(False),
    include_search: bool = Query(False),
    config: Config = Depends(get_config_dep),
) -> Dict[str, Any]:
    refresh_value = refresh if isinstance(refresh, bool) else bool(getattr(refresh, "default", False))
    include_search_value = (
        include_search
        if isinstance(include_search, bool)
        else bool(getattr(include_search, "default", False))
    )
    return _service(config).hotspot_detail(
        topic=topic,
        provider=provider,
        refresh=refresh_value,
        include_search=include_search_value,
    )


@router.post("/screen/check", response_model=ScreeningCheckResponse)
def screening_check(
    request: ScreeningCheckRequest,
    config: Config = Depends(get_config_dep),
) -> ScreeningCheckResponse:
    """Check supplied values against all strategy hard filters, without fetching."""
    _ensure_screening_enabled(config)
    strategies = load_all_strategies(ScreeningRuntimeConfig.from_env().strategies_dir)
    # Lookup catalog IDs only; never interpolate caller input into a file path.
    strategy = strategies.get(request.strategy)
    if strategy is None:
        raise api_error(422, "screening_invalid_strategy", "Unknown or disabled screening strategy.")
    if request.market not in strategy.screening.market_scope:
        raise api_error(422, "screening_invalid_market", "Strategy does not support this market.")
    checks = check_hard_filters(request.snapshot, strategy.screening.hard_filters)
    return ScreeningCheckResponse(
        strategy=strategy.name,
        strategy_version=strategy.version,
        market=request.market,
        passed=all(item["passed"] is True for item in checks),
        checks=checks,
    )


@router.post("/screen/tasks", status_code=202, response_model=ScreeningScreenAccepted)
def screening_start_screen_task(
    request: ScreeningScreenRequest,
    http_request: Request,
    config: Config = Depends(get_config_dep),
    db_manager: DatabaseManager = Depends(get_database_manager),
) -> ScreeningScreenAccepted:
    task_id = uuid.uuid4().hex
    task_queue = get_task_queue()
    # DSA-22: 提交即落台账。进程重启后，遗留 running 行会在启动钩子里被标记
    # interrupted，状态端点据此返回可诊断终态而不是裸 404。
    _ledger_call(db_manager, "record_screening_task_start",
                 task_id=task_id, strategy=request.strategy, market=request.market)

    def run_screen() -> Dict[str, Any]:
        task_queue.update_task_progress(
            task_id,
            20,
            "正在执行选股，外部数据源较慢时会持续后台运行",
        )
        _ledger_call(db_manager, "update_screening_task_ledger", task_id,
                     progress=20, message="正在执行选股")

        def report_progress(progress: int, message: str) -> None:
            task_queue.update_task_progress(task_id, progress, message)
            _ledger_call(db_manager, "update_screening_task_ledger", task_id,
                         progress=progress, message=message)

        try:
            result = _service(config, db_manager).screen(
                strategy=request.strategy,
                market=request.market,
                max_results=request.max_results,
                selection_seed=request.variant_seed,
                progress_callback=report_progress,
            )
        except Exception as exc:  # noqa: BLE001 - mirror terminal state to ledger, then re-raise.
            _ledger_call(db_manager, "update_screening_task_ledger", task_id,
                         status="failed", message="选股执行失败",
                         error=str(exc)[:500], finished=True)
            raise
        task_queue.update_task_progress(
            task_id,
            98,
            f"选股已完成，正在整理 {result.get('candidate_count', 0)} 条候选",
        )
        _ledger_call(db_manager, "update_screening_task_ledger", task_id,
                     status="completed", progress=100, message="选股已完成",
                     run_id=result.get("run_id"), finished=True)
        return result

    task = task_queue.submit_background_task(
        run_screen,
        stock_code="screening_screen",
        stock_name=f"{request.strategy} / {request.market}",
        report_type="screening_screen",
        message="选股任务已提交",
        task_id=task_id,
        trace_id=task_id,
    )
    return ScreeningScreenAccepted(
        task_id=task.task_id,
        trace_id=task.trace_id or task.task_id,
        status=task.status.value if isinstance(task.status, QueueTaskStatus) else str(task.status),
        message=task.message or "选股任务已提交",
        strategy=request.strategy,
        market=request.market,
        max_results=request.max_results,
    )


@router.get("/screen/tasks/{task_id}", response_model=ScreeningScreenTaskStatus)
def screening_screen_task_status(
    task_id: str,
    db_manager: DatabaseManager = Depends(get_database_manager),
) -> ScreeningScreenTaskStatus:
    task = get_task_queue().get_task(task_id)
    if task is None or task.report_type != "screening_screen":
        # DSA-22: 内存队列不跨重启。查台账：服务重启导致的中断返回可诊断的
        # interrupted/failed 终态（附 run_id 时前端还能走历史恢复），只有台账
        # 也没有记录才维持原 404。
        ledger = _ledger_call(db_manager, "get_screening_task_ledger", task_id)
        if isinstance(ledger, dict) and ledger.get("status") == "completed" and ledger.get("run_id"):
            # 完成后才重启：结果已在 screening_runs，直接恢复，前端无需重跑。
            run = _ledger_call(db_manager, "get_screening_run", str(ledger["run_id"]))
            if isinstance(run, dict) and isinstance(run.get("result"), dict):
                return ScreeningScreenTaskStatus(
                    task_id=task_id,
                    trace_id=ledger.get("task_id"),
                    status="completed",
                    progress=100,
                    message="选股已完成（从历史记录恢复）",
                    error=None,
                    result=run["result"],
                )
        if isinstance(ledger, dict) and ledger.get("status") in {"running", "interrupted", "failed"}:
            return ScreeningScreenTaskStatus(
                task_id=task_id,
                trace_id=ledger.get("task_id"),
                status="failed",
                progress=int(ledger.get("progress") or 0),
                message=ledger.get("message") or "任务因服务重启中断",
                error=ledger.get("error") or "服务在处理该任务期间被重启",
                result=None,
            )
        raise _screening_task_not_found(task_id)

    result = task.result if task.status == QueueTaskStatus.COMPLETED and isinstance(task.result, dict) else None
    return ScreeningScreenTaskStatus(
        task_id=task.task_id,
        trace_id=task.trace_id or task.task_id,
        status=task.status.value if isinstance(task.status, QueueTaskStatus) else str(task.status),
        progress=task.progress,
        message=task.message,
        error=task.error,
        result=result,
    )


@router.post("/screen")
def screening_screen(
    request: ScreeningScreenRequest,
    http_request: Request,
    config: Config = Depends(get_config_dep),
    db_manager: DatabaseManager = Depends(get_database_manager),
) -> Dict[str, Any]:
    return _service(config, db_manager).screen(
        strategy=request.strategy,
        market=request.market,
        max_results=request.max_results,
        selection_seed=request.variant_seed,
    )


@router.get("/history")
def screening_history(
    limit: int = Query(20, ge=1, le=100),
    strategy: str = Query("", max_length=64),
    market: str = Query("", max_length=16),
    config: Config = Depends(get_config_dep),
    db_manager: DatabaseManager = Depends(get_database_manager),
) -> Dict[str, Any]:
    return _service(config, db_manager).history(
        limit=limit,
        strategy=strategy,
        market=market,
    )


@router.get("/history/{run_id}")
def screening_history_detail(
    run_id: str,
    config: Config = Depends(get_config_dep),
    db_manager: DatabaseManager = Depends(get_database_manager),
) -> Dict[str, Any]:
    return _service(config, db_manager).history_detail(run_id)


@router.get("/source-history")
def screening_source_history(
    limit: int = Query(100, ge=1, le=100),
    config: Config = Depends(get_config_dep),
    db_manager: DatabaseManager = Depends(get_database_manager),
) -> Dict[str, Any]:
    return _service(config, db_manager).source_history(limit=limit)


class ScreeningPromoteRequest(BaseModel):
    top_n: int = Field(10, ge=1, le=30)


class ScreeningAnalyzeTopRequest(BaseModel):
    top_n: int = Field(5, ge=1, le=10)
    report_type: Literal["simple", "detailed", "full", "brief"] = "detailed"


@router.post("/runs/{run_id}/promote-watchlist")
def promote_screening_run_to_watchlist(
    run_id: str,
    request: Optional[ScreeningPromoteRequest] = None,
    config: Config = Depends(get_config_dep),
    db_manager: DatabaseManager = Depends(get_database_manager),
    config_service: SystemConfigService = Depends(get_system_config_service),
) -> Dict[str, Any]:
    from src.services.screening_funnel_service import promote_screening_to_watchlist

    _ensure_screening_enabled(config)
    req = request or ScreeningPromoteRequest()
    try:
        return promote_screening_to_watchlist(
            run_id, top_n=req.top_n, db_manager=db_manager, config_service=config_service,
        )
    except HTTPException:
        raise
    except LookupError as exc:
        raise api_error(404, "screening_run_not_found", str(exc)) from exc
    except ConfigConflictError as exc:
        raise api_error(409, "config_conflict", str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail={"error": "screening_promote_failed", "message": str(exc)},
        ) from exc


@router.post("/runs/{run_id}/analyze-top")
def analyze_screening_run_top(
    run_id: str,
    request: Optional[ScreeningAnalyzeTopRequest] = None,
    config: Config = Depends(get_config_dep),
    db_manager: DatabaseManager = Depends(get_database_manager),
) -> Dict[str, Any]:
    from src.services.screening_funnel_service import analyze_screening_candidates

    _ensure_screening_enabled(config)
    req = request or ScreeningAnalyzeTopRequest()
    try:
        return analyze_screening_candidates(
            run_id,
            top_n=req.top_n,
            report_type=req.report_type,
            db_manager=db_manager,
        )
    except HTTPException:
        raise
    except LookupError as exc:
        raise api_error(404, "screening_run_not_found", str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail={"error": "screening_analyze_failed", "message": str(exc)},
        ) from exc

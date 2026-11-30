# -*- coding: utf-8 -*-
"""Shared execution lock for market review runs."""

import logging
import errno
import os
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional

from src.config import Config

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback
    fcntl = None


_market_review_lock = threading.Lock()
# DSA-26: per-region in-process guard so cn and us reviews run in parallel while
# two runs of the *same* region still serialize. Keyed by the normalized region
# token ("cn"/"us"/...); the legacy combined/None path uses key "" (exclusive).
_market_review_running_keys: set[str] = set()
_MARKET_REVIEW_LOCK_STALE_TTL_SECONDS = 24 * 60 * 60
logger = logging.getLogger(__name__)


@dataclass
class MarketReviewExecutionLock:
    handle: Any
    path: Path
    uses_flock: bool
    region_key: str = ""
    # H-1: secondary handle used by the two-tier protocol when a combined run
    # must hold both the global file and the shared-coordination file.
    extra_handles: tuple = ()
    extra_paths: tuple = ()


def _region_lock_key(region: Optional[str]) -> str:
    """Normalize a region into a lock key.

    A single market region (``cn``/``us``/...) gets its own key so different
    markets can run concurrently. Multi-region (``both`` / ``cn,us``) or ``None``
    collapses to the empty key, which stays globally exclusive to avoid racing a
    per-region run against a combined run that also writes that region.
    """
    token = str(region or "").strip().lower()
    if not token:
        return ""
    # Any combined/legacy marker -> exclusive global key.
    if "," in token or token in {"both", "all"}:
        return ""
    return token


def _lock_dir(config: Config) -> Path:
    database_path = getattr(config, "database_path", "./data/stock_analysis.db")
    return Path(database_path).parent


def _coordination_lock_path(config: Config) -> Path:
    """Shared coordination file used to make global and per-region runs exclusive.

    ``flock`` only serializes the *same* inode, so separate
    ``market_review.lock`` / ``market_review.cn.lock`` files cannot express
    "combined run must not overlap a single-region run". Every acquirer now
    also touches this single coordination file:

    * per-region run -> **shared** (LOCK_SH) hold + exclusive hold on its own file
    * combined/None run -> **exclusive** (LOCK_EX) hold on this file

    Shared holders coexist (so ``cn`` and ``us`` still run in parallel) while an
    exclusive holder excludes every shared holder and vice versa.
    """
    return _lock_dir(config) / "market_review.gate.lock"


def market_review_lock_path(config: Config, region: Optional[str] = None) -> Path:
    key = _region_lock_key(region)
    # Empty key keeps the historical filename (backward compatible).
    filename = "market_review.lock" if not key else f"market_review.{key}.lock"
    return _lock_dir(config) / filename


def _write_market_review_lock_metadata(handle: Any) -> None:
    handle.seek(0)
    handle.truncate()
    handle.write(f"pid={os.getpid()}\nstarted_at={datetime.now().isoformat()}\n")
    handle.flush()


def _is_process_alive(pid: int) -> bool:
    if pid <= 0:
        return False

    if os.name == "nt":
        return _is_windows_process_alive(pid)

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def _is_windows_process_alive(pid: int) -> bool:
    try:
        import ctypes
    except ImportError:  # pragma: no cover - ctypes is part of stdlib
        return True

    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        process_query_limited_information = 0x1000
        handle = kernel32.OpenProcess(
            process_query_limited_information,
            False,
            pid,
        )
        if not handle:
            return ctypes.get_last_error() != 87

        try:
            exit_code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return True
            return exit_code.value == 259
        finally:
            kernel32.CloseHandle(handle)
    except Exception as exc:
        logger.warning("Windows process liveness probe failed, conservatively treating as still running: %s", exc)
        return True


def _read_lock_metadata(lock_path: Path) -> dict[str, str]:
    try:
        raw = lock_path.read_text(encoding="utf-8")
    except OSError:
        return {}

    metadata: dict[str, str] = {}
    for line in raw.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            metadata[key.strip()] = value.strip()
    return metadata


def _is_lock_file_expired(lock_path: Path) -> bool:
    try:
        modified_at = datetime.fromtimestamp(lock_path.stat().st_mtime)
    except OSError:
        return False

    return datetime.now() - modified_at > timedelta(
        seconds=_MARKET_REVIEW_LOCK_STALE_TTL_SECONDS
    )


def _is_stale_lock(lock_path: Path) -> bool:
    metadata = _read_lock_metadata(lock_path)
    pid_raw = metadata.get("pid")
    if not pid_raw:
        return _is_lock_file_expired(lock_path)

    try:
        pid = int(pid_raw)
    except ValueError:
        return _is_lock_file_expired(lock_path)

    if not _is_process_alive(pid):
        return True

    started_raw = metadata.get("started_at")
    if not started_raw:
        return False

    try:
        started_at = datetime.fromisoformat(started_raw)
    except ValueError:
        return True

    return datetime.now() - started_at > timedelta(
        seconds=_MARKET_REVIEW_LOCK_STALE_TTL_SECONDS
    )


def _try_flock(handle: Any, operation: int) -> bool:
    """Non-blocking flock; returns False when another process holds it."""
    try:
        fcntl.flock(handle.fileno(), operation | fcntl.LOCK_NB)
    except (BlockingIOError, OSError) as exc:
        if isinstance(exc, BlockingIOError) or getattr(exc, "errno", None) in (
            errno.EACCES,
            errno.EAGAIN,
        ):
            return False
        raise
    return True


def try_acquire_market_review_lock(
    config: Config,
    region: Optional[str] = None,
) -> Optional[MarketReviewExecutionLock]:
    """Acquire a process-local and same-host lock for market-review execution.

    The lock combines an in-process guard with a file lock. It prevents API,
    CLI, and scheduler market-review entrypoints in the same runtime from
    overlapping, and also dedupes same-host processes that share the data path.
    It does not provide cross-host/container dedupe for multi-instance deploys.

    DSA-26 / H-1: the lock is per-region **and** still globally consistent
    across processes. Two tiers are used:

    1. ``market_review.gate.lock`` -- a shared/exclusive coordination file.
       Single-region runs take it **shared** (so ``cn`` and ``us`` coexist);
       combined runs (``both`` / ``None``) take it **exclusive**, which blocks
       every single-region run and vice versa.
    2. ``market_review.<region>.lock`` (or the legacy ``market_review.lock``
       for combined runs) -- an exclusive per-scope file, so two runs of the
       *same* region still serialize.
    """
    region_key = _region_lock_key(region)
    lock_path = market_review_lock_path(config, region)
    gate_path = _coordination_lock_path(config)

    with _market_review_lock:
        # Global (empty) key is exclusive against ANY held lock (so a combined
        # "both" run never overlaps a per-region run, in either direction); a
        # region key is blocked by the global key or the same region only.
        if region_key == "":
            if _market_review_running_keys:
                return None
        elif "" in _market_review_running_keys or region_key in _market_review_running_keys:
            return None

        for path in (lock_path, gate_path):
            path.parent.mkdir(parents=True, exist_ok=True)

        if fcntl is not None:
            # Tier 1: coordination gate (shared for a single region).
            gate_handle = open(gate_path, "a+", encoding="utf-8")
            gate_mode = fcntl.LOCK_EX if region_key == "" else fcntl.LOCK_SH
            if not _try_flock(gate_handle, gate_mode):
                gate_handle.close()
                return None

            # Tier 2: exclusive scope file (per region, or legacy global file).
            handle = open(lock_path, "a+", encoding="utf-8")
            if not _try_flock(handle, fcntl.LOCK_EX):
                handle.close()
                try:
                    fcntl.flock(gate_handle.fileno(), fcntl.LOCK_UN)
                finally:
                    gate_handle.close()
                return None
            uses_flock = True
        else:  # pragma: no cover - exercised only on platforms without fcntl
            gate_handle = None
            fd: Optional[int] = None
            for _ in range(2):
                try:
                    fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_RDWR)
                    break
                except FileExistsError:
                    if not _is_stale_lock(lock_path):
                        return None

                    logger.warning("Detected stale market_review.lock, attempting cleanup and retry.")
                    try:
                        lock_path.unlink()
                    except OSError as exc:
                        logger.warning("Failed to clean up stale market_review.lock: %s", exc)
                        return None

            if fd is None:
                return None

            handle = os.fdopen(fd, "w+", encoding="utf-8")
            uses_flock = False

        _write_market_review_lock_metadata(handle)
        if gate_handle is not None:
            try:
                _write_market_review_lock_metadata(gate_handle)
            except OSError as exc:  # pragma: no cover - metadata is advisory
                logger.debug("Failed to write gate metadata: %s", exc)
        _market_review_running_keys.add(region_key)
        extra_handles = (gate_handle,) if gate_handle is not None else ()
        return MarketReviewExecutionLock(
            handle=handle,
            path=lock_path,
            uses_flock=uses_flock,
            region_key=region_key,
            extra_handles=extra_handles,
            extra_paths=(gate_path,) if gate_handle is not None else (),
        )


def release_market_review_lock(
    lock_token: Optional[MarketReviewExecutionLock],
) -> None:
    if lock_token is None:
        return

    with _market_review_lock:
        _market_review_running_keys.discard(getattr(lock_token, "region_key", ""))

    try:
        if lock_token.uses_flock and fcntl is not None:
            fcntl.flock(lock_token.handle.fileno(), fcntl.LOCK_UN)
    finally:
        lock_token.handle.close()
        if not lock_token.uses_flock:
            try:
                lock_token.path.unlink()
            except FileNotFoundError:
                pass
        # Release the coordination gate last so the region file is already
        # free by the time another process can win the gate.
        for extra in getattr(lock_token, "extra_handles", ()):
            try:
                if lock_token.uses_flock and fcntl is not None:
                    fcntl.flock(extra.fileno(), fcntl.LOCK_UN)
            finally:
                extra.close()

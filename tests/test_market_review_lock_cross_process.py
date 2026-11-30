# -*- coding: utf-8 -*-
"""H-1 regression: cross-process market-review lock protocol.

``flock`` only serializes the same inode, so the previous design (a separate
``market_review.lock`` for combined runs and ``market_review.<region>.lock`` for
single-region runs) let a combined run overlap a single-region run in another
process. These tests spawn REAL child processes — the in-process
``_market_review_running_keys`` set cannot mask the bug here.
"""

import os
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

# Child holds the lock for HOLD_SECONDS, then releases and exits.
_HOLDER = textwrap.dedent(
    """
    import sys, time
    sys.path.insert(0, {repo!r})
    from types import SimpleNamespace
    from src.core.market_review_lock import (
        try_acquire_market_review_lock,
        release_market_review_lock,
    )

    config = SimpleNamespace(database_path={db!r})
    region = {region!r}
    if region == "__none__":
        region = None
    token = try_acquire_market_review_lock(config, region)
    if token is None:
        print("BLOCKED", flush=True)
        sys.exit(3)
    print("ACQUIRED", flush=True)
    time.sleep({hold})
    release_market_review_lock(token)
    print("RELEASED", flush=True)
    """
)

# Child tries once and reports whether it got the lock.
_PROBER = textwrap.dedent(
    """
    import sys
    sys.path.insert(0, {repo!r})
    from types import SimpleNamespace
    from src.core.market_review_lock import (
        try_acquire_market_review_lock,
        release_market_review_lock,
    )

    config = SimpleNamespace(database_path={db!r})
    region = {region!r}
    if region == "__none__":
        region = None
    token = try_acquire_market_review_lock(config, region)
    if token is None:
        print("BLOCKED", flush=True)
        sys.exit(0)
    print("ACQUIRED", flush=True)
    release_market_review_lock(token)
    """
)


class MarketReviewCrossProcessLockTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self._tmp.name) / "stock_analysis.db")
        self._children: list[subprocess.Popen] = []

    def tearDown(self) -> None:
        for proc in self._children:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
        self._tmp.cleanup()

    def _spawn(self, template: str, region, hold: float = 0.0) -> subprocess.Popen:
        code = template.format(repo=str(REPO_ROOT), db=self.db_path, region=region, hold=hold)
        proc = subprocess.Popen(
            [sys.executable, "-c", code],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(REPO_ROOT),
        )
        self._children.append(proc)
        return proc

    @staticmethod
    def _readline(proc: subprocess.Popen, timeout: float = 20.0) -> str:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            line = proc.stdout.readline()
            if line:
                return line.decode().strip()
            if proc.poll() is not None:
                break
            time.sleep(0.01)
        stderr = proc.stderr.read().decode() if proc.stderr else ""
        raise AssertionError(f"child produced no verdict; stderr={stderr!r}")

    def _assert_probe(self, region, expected: str) -> None:
        proc = self._spawn(_PROBER, region)
        verdict = self._readline(proc)
        proc.wait(timeout=20)
        self.assertEqual(verdict, expected, f"region={region!r} expected {expected}")

    def test_different_regions_run_in_parallel_across_processes(self) -> None:
        holder = self._spawn(_HOLDER, "cn", hold=3.0)
        self.assertEqual(self._readline(holder), "ACQUIRED")
        # 'us' must still acquire while 'cn' is held by another process.
        self._assert_probe("us", "ACQUIRED")

    def test_same_region_blocks_across_processes(self) -> None:
        holder = self._spawn(_HOLDER, "cn", hold=3.0)
        self.assertEqual(self._readline(holder), "ACQUIRED")
        self._assert_probe("cn", "BLOCKED")

    def test_combined_run_blocks_single_region_across_processes(self) -> None:
        """The H-1 bug: 'both' must not overlap a held 'cn' run."""
        holder = self._spawn(_HOLDER, "cn", hold=3.0)
        self.assertEqual(self._readline(holder), "ACQUIRED")
        self._assert_probe("__none__", "BLOCKED")
        self._assert_probe("both", "BLOCKED")

    def test_single_region_blocks_while_combined_run_held(self) -> None:
        """Reverse direction: 'cn'/'us' must not start during a 'both' run."""
        holder = self._spawn(_HOLDER, "__none__", hold=3.0)
        self.assertEqual(self._readline(holder), "ACQUIRED")
        self._assert_probe("cn", "BLOCKED")
        self._assert_probe("us", "BLOCKED")

    def test_lock_is_reusable_after_holder_exits(self) -> None:
        holder = self._spawn(_HOLDER, "cn", hold=0.3)
        self.assertEqual(self._readline(holder), "ACQUIRED")
        holder.wait(timeout=20)
        self._assert_probe("cn", "ACQUIRED")


if __name__ == "__main__":
    unittest.main()

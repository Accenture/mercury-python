"""What the log-masking filter costs: lines per second through a handler that formats each line
and writes nowhere, with an even mix of a plain line, a line with an address and a trace record -
without the filter and with the rules of the sample file.

    python extensions/log-masking/dev/cost.py
"""

from __future__ import annotations

import importlib.util
import logging
import sys
import time
from pathlib import Path
from typing import Any

from mercury_composable.log import EngineJsonFormatter

_HERE = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("log_masking_cost", _HERE / "log_masking.py")
assert _spec is not None
assert _spec.loader is not None
masking: Any = importlib.util.module_from_spec(_spec)
sys.modules["log_masking_cost"] = masking
_spec.loader.exec_module(masking)

LINES = 150_000


class _Nowhere(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        self.format(record)


def _run(handler: logging.Handler) -> float:
    logger = logging.getLogger("log.masking.cost")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    logger.handlers[:] = [handler]
    trace = {"trace": {"path": "GET /api/profile/100", "service": "hello.world", "success": True,
                       "status": 200, "exec_time": 0.25, "id": "5f0e9c1c7a2f4c0b9d0c1b2a3f4e5d6c"},
             "annotations": {"user": "someone@example.com", "attempt": 2}}
    started = time.perf_counter()
    for at in range(LINES // 3):
        logger.info("Loaded PUBLIC hello.python, instances=%d", at)
        logger.info("signing in %s with password=%s", "someone@example.com", "sample-word")
        logger.info(trace)
    return LINES / (time.perf_counter() - started)


def main() -> None:
    plain = _Nowhere()
    plain.setFormatter(EngineJsonFormatter(compact=True))
    masked = _Nowhere()
    masked.setFormatter(EngineJsonFormatter(compact=True))
    sample = _HERE / "sample" / "log-masking.yaml"
    masked.addFilter(masking.MaskingFilter(masking.MaskingRules.load(f"file:{sample}")))
    # the first run of each warms the interpreter
    for handler in (plain, masked):
        _run(handler)
    print(f"without the filter: {_run(plain):,.0f} lines per second")
    print(f"with the sample rules: {_run(masked):,.0f} lines per second")


if __name__ == "__main__":
    main()

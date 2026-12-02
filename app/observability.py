from __future__ import annotations

import json
import logging
from collections import defaultdict


logger = logging.getLogger(__name__)
_STATEMENT_STAGES = ("render", "ocr", "layout", "reconciliation", "vlm")


class StatementJobObservability:
    """Collect privacy-safe statement pipeline timings and aggregate counts."""

    def __init__(self, *, job_id: str) -> None:
        self.job_id = job_id
        self._stage_durations: defaultdict[str, float] = defaultdict(
            float, {stage: 0.0 for stage in _STATEMENT_STAGES}
        )
        self._vlm_calls = 0

    def add_stage_duration(self, stage: str, duration_seconds: float) -> None:
        self._stage_durations[stage] += duration_seconds

    def record_vlm_call(self) -> None:
        self._vlm_calls += 1

    def log_completion(
        self,
        *,
        page_count: int,
        transaction_count: int,
        exception_count: int,
        review_count: int,
    ) -> None:
        logger.info(
            json.dumps(
                {
                    "event": "statement_pipeline_completed",
                    "job_id": self.job_id,
                    "stage_durations_seconds": dict(self._stage_durations),
                    "counts": {
                        "pages": page_count,
                        "transactions": transaction_count,
                        "exceptions": exception_count,
                        "vlm_calls": self._vlm_calls,
                        "autopost": 0,
                        "review": review_count,
                    },
                },
                sort_keys=True,
            )
        )

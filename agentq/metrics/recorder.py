"""Per-probe and per-session metrics recorder with JSONL persistence."""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


@dataclass
class ProbeMetric:
    """Telemetry record for a single probe."""

    probe_id: str
    session_id: str
    mode: str
    status: str
    route: str
    label: str
    elapsed_ms: float
    db_queries: int
    estimated_rows_scanned: int
    actual_rows_scanned: int
    timestamp: str = field(default_factory=lambda: datetime.now(UTC).isoformat())


class MetricsRecorder:
    """In-memory and JSONL metrics recorder."""

    def __init__(self, log_path: Path | None = None) -> None:
        self.log_path = log_path
        self._records: list[ProbeMetric] = []

    def record(self, metric: ProbeMetric) -> None:
        self._records.append(metric)
        if self.log_path is not None:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(asdict(metric)) + "\n")

    def summary(self, session_id: str | None = None) -> dict[str, Any]:
        records = (
            [r for r in self._records if r.session_id == session_id]
            if session_id is not None
            else self._records
        )
        total = len(records)
        if total == 0:
            return {
                "session_id": session_id,
                "total_probes": 0,
                "ok_probes": 0,
                "error_probes": 0,
                "total_db_queries": 0,
                "total_rows_scanned": 0,
                "total_elapsed_ms": 0.0,
                "cache_hits": 0,
                "cache_hit_rate": 0.0,
                "routes": {},
                "labels": {},
            }

        routes = Counter(r.route for r in records)
        labels = Counter(r.label for r in records)
        cache_hits = sum(1 for r in records if r.route in ("cache", "partial-cache", "schema"))
        return {
            "session_id": session_id,
            "total_probes": total,
            "ok_probes": sum(1 for r in records if r.status == "ok"),
            "error_probes": sum(1 for r in records if r.status == "error"),
            "total_db_queries": sum(r.db_queries for r in records),
            "total_rows_scanned": sum(r.actual_rows_scanned for r in records),
            "total_elapsed_ms": round(sum(r.elapsed_ms for r in records), 3),
            "cache_hits": cache_hits,
            "cache_hit_rate": round(cache_hits / total, 4),
            "routes": dict(routes),
            "labels": dict(labels),
        }

    def clear(self) -> None:
        self._records.clear()

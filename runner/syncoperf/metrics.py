# SPDX-License-Identifier: Apache-2.0
"""Aggregate Gatling request records into comparison-friendly metrics."""

import math
import statistics
from collections import Counter, defaultdict
from typing import Dict, Iterable, List, Optional, Union

from .logparser import RequestRecord


def _percentile(sorted_values: List[int], fraction: float) -> Optional[float]:
    if not sorted_values:
        return None
    if len(sorted_values) == 1:
        return float(sorted_values[0])
    position = (len(sorted_values) - 1) * fraction
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return float(sorted_values[lower])
    weight = position - lower
    return sorted_values[lower] + (sorted_values[upper] - sorted_values[lower]) * weight


def _latency_stats(latencies: List[int]) -> Dict[str, Optional[Union[float, int]]]:
    if not latencies:
        return {
            "min": None,
            "max": None,
            "mean": None,
            "stddev": None,
            "p50": None,
            "p75": None,
            "p90": None,
            "p95": None,
            "p99": None,
            "p999": None,
        }
    ordered = sorted(latencies)
    mean = math.fsum(ordered) / len(ordered)
    stddev = statistics.pstdev(ordered) if len(ordered) > 1 else 0.0
    return {
        "min": ordered[0],
        "max": ordered[-1],
        "mean": round(mean, 2),
        "stddev": round(stddev, 2),
        "p50": round(_percentile(ordered, 0.50) or 0.0, 2),
        "p75": round(_percentile(ordered, 0.75) or 0.0, 2),
        "p90": round(_percentile(ordered, 0.90) or 0.0, 2),
        "p95": round(_percentile(ordered, 0.95) or 0.0, 2),
        "p99": round(_percentile(ordered, 0.99) or 0.0, 2),
        "p999": round(_percentile(ordered, 0.999) or 0.0, 2),
    }


def _aggregate(records: List[RequestRecord], duration_seconds: float) -> dict:
    latencies = [record.latency_ms for record in records]
    ok = sum(1 for record in records if record.ok)
    ko = len(records) - ok
    count = len(records)
    throughput = count / duration_seconds if duration_seconds > 0 else 0.0
    return {
        "count": count,
        "ok": ok,
        "ko": ko,
        "errorRate": round(ko / count, 6) if count else 0.0,
        "throughput": round(throughput, 2),
        "latency": _latency_stats(latencies),
    }


def _group(records: Iterable[RequestRecord], key) -> Dict[str, List[RequestRecord]]:
    grouped: Dict[str, List[RequestRecord]] = defaultdict(list)
    for record in records:
        grouped[key(record)].append(record)
    return dict(grouped)


def compute_metrics(records: List[RequestRecord], configured_duration_seconds: int) -> dict:
    if records:
        start_ms = min(record.start_ms for record in records)
        end_ms = max(record.end_ms for record in records)
        measured_seconds = max(0.001, (end_ms - start_ms) / 1000.0)
    else:
        start_ms = end_ms = 0
        measured_seconds = float(configured_duration_seconds)

    overall = _aggregate(records, measured_seconds)

    by_request = {
        name: _aggregate(group, measured_seconds)
        for name, group in _group(records, lambda record: record.name).items()
    }
    by_scenario = {
        name: _aggregate(group, measured_seconds)
        for name, group in _group(
            records,
            lambda record: record.name.split(".", 1)[0] if "." in record.name else record.name,
        ).items()
    }

    timeline: Dict[int, List[int]] = defaultdict(lambda: [0, 0])
    for record in records:
        bucket = record.start_ms // 1000
        timeline[bucket][0 if record.ok else 1] += 1
    max_second = max(timeline) if timeline else 0
    timeline_rows = [
        {
            "second": second,
            "ok": timeline.get(second, [0, 0])[0],
            "ko": timeline.get(second, [0, 0])[1],
        }
        for second in range(0, max_second + 1)
    ]

    error_counter = Counter(record.message for record in records if not record.ok and record.message)
    errors = [{"message": message, "count": count} for message, count in error_counter.most_common(10)]

    return {
        "measuredSeconds": round(measured_seconds, 3),
        "startedAtMs": start_ms,
        "endedAtMs": end_ms,
        "requests": overall,
        "byRequest": dict(sorted(by_request.items())),
        "byScenario": dict(sorted(by_scenario.items())),
        "timeline": timeline_rows,
        "errors": errors,
    }

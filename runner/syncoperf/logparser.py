# SPDX-License-Identifier: Apache-2.0
"""Parser for the binary Gatling 3.16 simulation.log.

Gatling writes a compact binary log next to the HTML report. The format is stable for the
pinned Gatling version (see ``LogFileDataWriter`` / ``LogFileReader`` in Gatling's source).
Parsing it directly lets the harness discard the warm-up window and compute its own
percentiles instead of scraping the HTML report.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class RequestRecord:
    name: str
    start_ms: int
    end_ms: int
    ok: bool
    message: str = ""
    groups: tuple[str, ...] = ()

    @property
    def latency_ms(self) -> int:
        return max(0, self.end_ms - self.start_ms)


@dataclass
class RunInfo:
    gatling_version: str
    simulation: str
    start_epoch_ms: int
    description: str
    scenarios: list[str] = field(default_factory=list)
    assertion_count: int = 0


class _Reader:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.pos = 0
        self.cache: dict[int, str] = {}

    def _take(self, size: int) -> bytes:
        end = self.pos + size
        if end > len(self.data):
            raise EOFError(f"unexpected end of simulation.log at offset {self.pos}")
        value = self.data[self.pos:end]
        self.pos = end
        return value

    def u8(self) -> int:
        return self._take(1)[0]

    def boolean(self) -> bool:
        return self.u8() != 0

    def i32(self) -> int:
        return struct.unpack(">i", self._take(4))[0]

    def i64(self) -> int:
        return struct.unpack(">q", self._take(8))[0]

    def string(self) -> str:
        length = self.i32()
        if length == 0:
            return ""
        raw = self._take(length)
        coder = self.u8()
        if coder == 0:
            return raw.decode("latin-1")
        return raw.decode("utf-16-be", errors="replace")

    def cached_string(self) -> str:
        index = self.i32()
        if index > 0:
            value = self.string()
            self.cache[index] = value
            return value
        if index < 0:
            return self.cache.get(-index, "")
        return ""

    def groups(self) -> tuple[str, ...]:
        count = self.i32()
        return tuple(self.cached_string() for _ in range(count))

    def skip_bytes(self, size: int) -> None:
        self._take(size)


def read_gatling_log(path: Path) -> tuple[RunInfo, list[RequestRecord]]:
    reader = _Reader(path.read_bytes())
    header = reader.u8()
    if header != 0:
        raise ValueError(f"{path} does not start with a Gatling run record (header={header})")

    version = reader.string()
    simulation = reader.string()
    start_epoch_ms = reader.i64()
    description = reader.string()
    scenario_count = reader.i32()
    scenarios = [reader.string() for _ in range(scenario_count)]
    assertion_count = reader.i32()
    for _ in range(assertion_count):
        reader.skip_bytes(reader.i32())

    run = RunInfo(
        gatling_version=version,
        simulation=simulation,
        start_epoch_ms=start_epoch_ms,
        description=description,
        scenarios=scenarios,
        assertion_count=assertion_count,
    )

    records: list[RequestRecord] = []
    while reader.pos < len(reader.data):
        record_header = reader.u8()
        if record_header == 1:  # REQUEST
            groups = reader.groups()
            name = reader.cached_string()
            start_ms = reader.i32()
            end_ms = reader.i32()
            ok = reader.boolean()
            message = reader.cached_string()
            records.append(RequestRecord(name, start_ms, end_ms, ok, message, groups))
        elif record_header == 2:  # USER
            reader.i32()
            reader.boolean()
            reader.i32()
        elif record_header == 3:  # GROUP
            reader.groups()
            reader.i32()
            reader.i32()
            reader.i32()
            reader.boolean()
        elif record_header == 4:  # ERROR
            reader.cached_string()
            reader.i32()
        else:
            raise ValueError(f"unknown Gatling record header {record_header} at offset {reader.pos - 1}")

    return run, records

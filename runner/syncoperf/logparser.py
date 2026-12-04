# SPDX-License-Identifier: Apache-2.0
"""Parser for the binary Gatling 3.16 simulation.log.

Gatling writes a compact binary log next to the HTML report. The format is stable for the
pinned Gatling version (see ``LogFileDataWriter`` / ``LogFileReader`` in Gatling's source).
Parsing it directly lets the harness discard the warm-up window and compute its own
percentiles instead of scraping the HTML report.
"""

import struct
from pathlib import Path
from typing import Dict, List, Optional, Tuple


class RequestRecord:
    __slots__ = ("name", "start_ms", "end_ms", "ok", "message", "groups")

    def __init__(
        self,
        name: str,
        start_ms: int,
        end_ms: int,
        ok: bool,
        message: str = "",
        groups: Tuple[str, ...] = (),
    ) -> None:
        self.name = name
        self.start_ms = start_ms
        self.end_ms = end_ms
        self.ok = ok
        self.message = message
        self.groups = groups

    @property
    def latency_ms(self) -> int:
        return max(0, self.end_ms - self.start_ms)

    def __repr__(self) -> str:
        return (
            "RequestRecord(name={!r}, start_ms={!r}, end_ms={!r}, ok={!r}, "
            "message={!r}, groups={!r})".format(
                self.name, self.start_ms, self.end_ms, self.ok, self.message, self.groups
            )
        )


class RunInfo:
    __slots__ = (
        "gatling_version",
        "simulation",
        "start_epoch_ms",
        "description",
        "scenarios",
        "assertion_count",
    )

    def __init__(
        self,
        gatling_version: str,
        simulation: str,
        start_epoch_ms: int,
        description: str,
        scenarios: Optional[List[str]] = None,
        assertion_count: int = 0,
    ) -> None:
        self.gatling_version = gatling_version
        self.simulation = simulation
        self.start_epoch_ms = start_epoch_ms
        self.description = description
        self.scenarios = scenarios if scenarios is not None else []
        self.assertion_count = assertion_count

    def __repr__(self) -> str:
        return (
            "RunInfo(gatling_version={!r}, simulation={!r}, start_epoch_ms={!r}, "
            "description={!r}, scenarios={!r}, assertion_count={!r})".format(
                self.gatling_version,
                self.simulation,
                self.start_epoch_ms,
                self.description,
                self.scenarios,
                self.assertion_count,
            )
        )


class _Reader:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.pos = 0
        self.cache: Dict[int, str] = {}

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

    def groups(self) -> Tuple[str, ...]:
        count = self.i32()
        return tuple(self.cached_string() for _ in range(count))

    def skip_bytes(self, size: int) -> None:
        self._take(size)


def read_gatling_log(path: Path) -> Tuple[RunInfo, List[RequestRecord]]:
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

    records: List[RequestRecord] = []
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

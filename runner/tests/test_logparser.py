# SPDX-License-Identifier: Apache-2.0
"""Round-trip test for the binary Gatling log parser."""

from __future__ import annotations

import struct
import tempfile
import unittest
from pathlib import Path

from syncoperf.logparser import read_gatling_log


class LogWriter:
    def __init__(self) -> None:
        self.data = bytearray()
        self.cache: dict[str, int] = {}
        self.next_index = 1

    def byte(self, value: int) -> None:
        self.data.append(value & 0xFF)

    def boolean(self, value: bool) -> None:
        self.byte(1 if value else 0)

    def i32(self, value: int) -> None:
        self.data += struct.pack(">i", value)

    def i64(self, value: int) -> None:
        self.data += struct.pack(">q", value)

    def string(self, value: str) -> None:
        raw = value.encode("latin-1")
        self.i32(len(raw))
        if raw:
            self.data += raw
            self.byte(0)

    def cached(self, value: str) -> None:
        if value in self.cache:
            self.i32(-self.cache[value])
        else:
            index = self.next_index
            self.next_index += 1
            self.cache[value] = index
            self.i32(index)
            self.string(value)

    def groups(self) -> None:
        self.i32(0)


def build_log() -> bytes:
    writer = LogWriter()
    writer.byte(0)  # RUN
    writer.string("3.16.1")
    writer.string("org.apache.syncope.perf.BenchmarkSimulation")
    writer.i64(1_700_000_000_000)
    writer.string("test")
    writer.i32(1)
    writer.string("read")
    writer.i32(0)  # assertions

    writer.byte(2)  # USER (skipped)
    writer.i32(0)
    writer.boolean(True)
    writer.i32(10)

    writer.byte(1)  # REQUEST
    writer.groups()
    writer.cached("read.user")
    writer.i32(0)
    writer.i32(10)
    writer.boolean(True)
    writer.cached("")

    writer.byte(3)  # GROUP (skipped)
    writer.groups()
    writer.i32(0)
    writer.i32(10)
    writer.i32(10)
    writer.boolean(True)

    writer.byte(4)  # ERROR (skipped)
    writer.cached("boom")
    writer.i32(20)

    writer.byte(1)  # REQUEST
    writer.groups()
    writer.cached("search.user")
    writer.i32(20)
    writer.i32(40)
    writer.boolean(False)
    writer.cached("not found")

    return bytes(writer.data)


class LogParserTest(unittest.TestCase):
    def test_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "simulation.log"
            path.write_bytes(build_log())
            run, records = read_gatling_log(path)

        self.assertEqual("3.16.1", run.gatling_version)
        self.assertEqual("org.apache.syncope.perf.BenchmarkSimulation", run.simulation)
        self.assertEqual(["read"], run.scenarios)
        self.assertEqual(2, len(records))

        self.assertEqual("read.user", records[0].name)
        self.assertEqual(10, records[0].latency_ms)
        self.assertTrue(records[0].ok)

        self.assertEqual("search.user", records[1].name)
        self.assertEqual(20, records[1].latency_ms)
        self.assertFalse(records[1].ok)
        self.assertEqual("not found", records[1].message)


if __name__ == "__main__":
    unittest.main()

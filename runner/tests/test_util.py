# SPDX-License-Identifier: Apache-2.0
"""Tests for shared helpers that rely on version-sensitive standard-library APIs."""

import datetime as dt
import unittest

from syncoperf.util import parse_iso


class ParseIsoTest(unittest.TestCase):
    def test_zulu(self) -> None:
        value = parse_iso("2026-12-03T13:54:06.017Z")
        self.assertEqual(
            value,
            dt.datetime(2026, 12, 3, 13, 54, 6, 17000, tzinfo=dt.timezone.utc),
        )

    def test_nanoseconds_are_truncated(self) -> None:
        value = parse_iso("2026-12-03T13:54:06.017123456Z")
        self.assertEqual(value.microsecond, 17123)

    def test_offset(self) -> None:
        value = parse_iso("2026-12-03T13:54:06+02:00")
        self.assertEqual(value.utcoffset(), dt.timedelta(hours=2))

    def test_naive(self) -> None:
        value = parse_iso("2026-12-03T13:54:06")
        self.assertIsNone(value.tzinfo)

    def test_invalid(self) -> None:
        with self.assertRaises(ValueError):
            parse_iso("not-a-date")

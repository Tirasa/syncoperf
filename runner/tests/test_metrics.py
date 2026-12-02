# SPDX-License-Identifier: Apache-2.0
import unittest

from syncoperf.logparser import RequestRecord
from syncoperf.metrics import compute_metrics


class MetricsTest(unittest.TestCase):
    def test_aggregate_and_percentiles(self) -> None:
        records = [
            RequestRecord("read.user", 0, 10, True),
            RequestRecord("read.user", 1000, 1020, True),
            RequestRecord("read.user", 2000, 2100, False, "boom"),
            RequestRecord("search.user", 4000, 4050, True),
        ]
        metrics = compute_metrics(records, 1)

        self.assertEqual(4, metrics["requests"]["count"])
        self.assertEqual(3, metrics["requests"]["ok"])
        self.assertEqual(1, metrics["requests"]["ko"])
        self.assertAlmostEqual(4 / 4.05, metrics["requests"]["throughput"], 2)
        self.assertAlmostEqual(4.05, metrics["measuredSeconds"], 2)

        self.assertEqual(2, len(metrics["byRequest"]))
        self.assertEqual(3, metrics["byRequest"]["read.user"]["count"])
        self.assertEqual(1, metrics["byRequest"]["read.user"]["ko"])
        self.assertEqual(2, len(metrics["byScenario"]))
        self.assertEqual(10, metrics["byRequest"]["read.user"]["latency"]["min"])
        self.assertEqual(100, metrics["byRequest"]["read.user"]["latency"]["max"])

        self.assertEqual(5, len(metrics["timeline"]))
        self.assertEqual(1, metrics["timeline"][0]["ok"])
        self.assertEqual(1, metrics["timeline"][1]["ok"])
        self.assertEqual(1, metrics["timeline"][2]["ko"])
        self.assertEqual(1, metrics["timeline"][4]["ok"])

    def test_empty(self) -> None:
        metrics = compute_metrics([], 30)
        self.assertEqual(0, metrics["requests"]["count"])
        self.assertEqual(0.0, metrics["requests"]["errorRate"])
        self.assertEqual(30.0, metrics["measuredSeconds"])


if __name__ == "__main__":
    unittest.main()

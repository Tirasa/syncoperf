# SPDX-License-Identifier: Apache-2.0
import json
import tempfile
import unittest
from pathlib import Path

from syncoperf.sitegen import build_site

LABELS = {
    "syncope415": "Syncope 4.1.5 JVM",
    "syncope42": "Syncope 4.2.0 JVM",
    "jvm": "Syncope 5.0 JVM",
    "native": "Syncope 5.0 Native",
}


def variant(name: str) -> dict:
    return {
        "status": "ok",
        "variant": name,
        "label": LABELS[name],
        "runtime": "native" if name == "native" else "jvm",
        "baseline": name == "jvm",
        "image": f"apache/syncope-{name}:test",
        "startup": {"selfMs": 1000.0, "readyMs": 2000.0, "probeAttempts": 1},
        "resources": {
            "idleMemoryBytes": 100 * 1024 * 1024,
            "peakMemoryBytes": 200 * 1024 * 1024,
            "avgCpuCores": 1.0,
        },
        "metrics": {
            "measuredSeconds": 10.0,
            "timeline": [{"second": 0, "ok": 10, "ko": 0}, {"second": 1, "ok": 9, "ko": 0}],
            "requests": {
                "count": 100,
                "ok": 100,
                "ko": 0,
                "errorRate": 0.0,
                "throughput": 10.0,
                "latency": {"p50": 1.0, "p95": 2.0, "p99": 3.0},
            },
            "byRequest": {
                "read.user": {
                    "count": 50,
                    "ok": 50,
                    "ko": 0,
                    "errorRate": 0.0,
                    "throughput": 5.0,
                    "latency": {"p50": 1.0, "p95": 2.0, "p99": 3.0},
                }
            },
        },
    }


def run_document() -> dict:
    return {
        "schemaVersion": 1,
        "runId": "run-1",
        "startedAt": "2026-12-02T10:00:00Z",
        "finishedAt": "2026-12-02T10:10:00Z",
        "profile": "quick",
        "order": ["syncope415", "syncope42", "jvm", "native"],
        "hardware": {
            "cpu": {"model": "Test CPU", "logicalCpus": 8},
            "memoryBytes": 16 * 1024 * 1024 * 1024,
            "os": {"name": "Test OS"},
            "kernel": "test",
        },
        "software": {"docker": "test", "java": "test", "images": {}},
        "config": {
            "core": {"env": {"DB_POOL_MAX": "100", "DB_POOL_MIN": "25"}},
            "variants": {
                name: {"label": LABELS[name], "runtime": "native" if name == "native" else "jvm",
                       "baseline": name == "jvm"}
                for name in LABELS
            },
        },
        "seed": {"key": "seed-jvm", "seedUsers": 10, "userCount": 10, "attrs": ["email"],
                 "dumpBytes": 1024, "postgresVersion": "PostgreSQL 19"},
        "seeds": {
            name: {"key": f"seed-{name}", "label": f"{LABELS[name]} seed", "seedUsers": 10,
                   "userCount": 10, "attrs": ["email"], "dumpBytes": 1024,
                   "postgresVersion": "PostgreSQL 19"}
            for name in LABELS
        },
        "variants": {name: variant(name) for name in LABELS},
        "warnings": [],
        "valid": True,
    }


class SitegenTest(unittest.TestCase):
    def test_build(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            results = Path(tmp) / "results"
            out = Path(tmp) / "site"
            run_dir = results / "run-1"
            run_dir.mkdir(parents=True)
            (run_dir / "run.json").write_text(json.dumps(run_document()), encoding="utf-8")

            build_site(results, out)

            index = (out / "index.html").read_text(encoding="utf-8")
            self.assertIn("run-1", index)
            self.assertIn("Syncope 4.1.5 JVM", index)
            self.assertIn("Syncope 4.2.0 JVM", index)
            self.assertIn("Syncope 5.0 Native", index)
            self.assertIn("throughput-chart", index)
            self.assertTrue((out / "runs" / "run-1.html").is_file())
            self.assertTrue((out / "methodology.html").is_file())
            data = json.loads((out / "results.json").read_text(encoding="utf-8"))
            self.assertEqual(1, len(data["runs"]))


if __name__ == "__main__":
    unittest.main()

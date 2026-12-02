# SPDX-License-Identifier: Apache-2.0
import unittest

from syncoperf.config import SCENARIO_ORDER, _allocate_vus
from syncoperf.util import docker_name, safe_slug


class ConfigTest(unittest.TestCase):
    def test_vu_allocation(self) -> None:
        weights = {"read": 0.35, "search": 0.25, "crud": 0.30, "login": 0.10}
        self.assertEqual(
            {"read": 18, "search": 12, "crud": 15, "login": 5},
            _allocate_vus(50, weights),
        )
        self.assertEqual(50, sum(_allocate_vus(50, weights).values()))
        self.assertEqual(set(SCENARIO_ORDER), set(_allocate_vus(50, weights)))

    def test_slug_and_docker_name(self) -> None:
        self.assertNotIn("/", safe_slug("../../etc/passwd"))
        self.assertLessEqual(len(docker_name("x" * 200)), 63)
        self.assertEqual(docker_name("a:b c"), "a-b-c")


if __name__ == "__main__":
    unittest.main()

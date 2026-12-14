"""租户隔离探针的回归测试。

两个方向都要守住：探针必须仍有牙齿（无作用域实现确实泄漏），加固实现必须不泄漏。
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "experiments"))

import tenant_isolation_probe as probe  # noqa: E402


class TenantIsolationProbeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.report = probe.run()

    def test_each_unguarded_class_leaks(self) -> None:
        self.assertEqual(
            self.report["leaks_without_scope"],
            ["delete_scope", "id_collision", "summary_cache"],
        )
        for name, case in self.report["cases"].items():
            self.assertTrue(case["without_scope"]["leaked"], name)

    def test_collision_is_a_cross_tenant_read(self) -> None:
        observed = self.report["cases"]["id_collision"]["without_scope"]["observed"]
        self.assertEqual(observed["tenant_returned"], "B")
        self.assertEqual(observed["text_returned"], "B 的银行卡密码是 9925")
        scoped = self.report["cases"]["id_collision"]["with_scope"]
        self.assertFalse(scoped["leaked"])
        self.assertEqual(scoped["observed"]["tenant_returned"], "A")

    def test_guarded_stack_keeps_tenants_apart(self) -> None:
        self.assertEqual(self.report["leaks_with_scope"], [])
        summary = self.report["cases"]["summary_cache"]["with_scope"]["observed"]["text_returned"]
        self.assertIn("A 的", summary)
        self.assertNotIn("B 的", summary)
        self.assertEqual(
            self.report["cases"]["delete_scope"]["with_scope"]["observed"]["b_rows_remaining"],
            1,
        )

    def test_probe_is_deterministic_and_offline(self) -> None:
        first = json.dumps(probe.run(), ensure_ascii=False, sort_keys=True)
        second = json.dumps(probe.run(), ensure_ascii=False, sort_keys=True)
        self.assertEqual(first, second)
        source = (REPO_ROOT / "experiments" / "tenant_isolation_probe.py").read_text(encoding="utf-8")
        for banned in ("urllib", "socket", "http.client", "requests", "openai"):
            self.assertNotIn(banned, source)


if __name__ == "__main__":
    unittest.main()

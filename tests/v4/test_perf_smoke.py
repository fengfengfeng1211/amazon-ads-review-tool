# -*- coding: utf-8 -*-
"""T17 性能基准脚本冒烟测试（小样本，不运行 17 万行完整基准）。

验证 `scripts/perf_t17.py` 的合成数据生成、V4 全流程（解析/计算/落库/HTTP 查询/导出）
与 V3.3 核心流程可复现运行；完整 17 万行结果由脚本与 T9 报告记录，不放入单元测试定时。
"""

from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _load_perf_module():
    path = REPO_ROOT / "scripts" / "perf_t17.py"
    spec = importlib.util.spec_from_file_location("perf_t17_module", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules["perf_t17_module"] = mod
    spec.loader.exec_module(mod)
    return mod


class TestPerfBenchmarkSmoke(unittest.TestCase):
    def test_small_synthetic_pipeline_v4_and_v3(self):
        perf = _load_perf_module()
        with tempfile.TemporaryDirectory(prefix="aoas-v4-perfsmoke-") as tmp:
            work = Path(tmp)
            data_file = work / "synthetic_ads_200.xlsx"
            meta = perf.build_synthetic_workbook(data_file, rows=200)
            self.assertEqual(meta["rows"], 200)
            self.assertGreater(meta["size_bytes"], 0)
            self.assertTrue(data_file.is_file())

            v4 = perf.run_v4_once(data_file, work, 1)
            self.assertEqual(v4["engine"], "v4")
            self.assertEqual(v4["stages"]["parse"]["rows"], 200)
            self.assertEqual(v4["stages"]["compute"]["rows"], 200)
            self.assertEqual(v4["stages"]["compute"]["errors"], 0)
            self.assertEqual(v4["stages"]["write"]["rows"], 200)
            self.assertTrue(v4["stages"]["query"]["http_ok"], v4["stages"]["query"])
            self.assertEqual(v4["stages"]["query"]["timeouts"], 0)
            self.assertGreater(v4["stages"]["export"]["rows"], 0)
            self.assertGreater(v4["stages"]["export"]["size_bytes"], 0)
            for stage in ("parse", "compute", "write", "query", "export"):
                self.assertGreater(v4["stages"][stage]["ms"], 0)
                self.assertIn(stage, v4["memory"]["stage_peaks_bytes"])
            self.assertGreater(v4["memory"]["peak_working_set_bytes"], 0)
            self.assertGreater(v4["memory"]["sampled_peak_working_set_bytes"], 0)

            v3 = perf.run_v3_once(data_file, work, 1)
            self.assertEqual(v3["engine"], "v3")
            self.assertEqual(v3["stages"]["parse"]["rows"], 200)
            self.assertGreater(v3["stages"]["compute"]["analyzed"], 0)
            self.assertGreater(v3["stages"]["write"]["ledger_rows"], 0)
            for stage in ("parse", "compute", "write"):
                self.assertGreater(v3["stages"][stage]["ms"], 0)
            self.assertGreater(v3["memory"]["peak_working_set_bytes"], 0)


if __name__ == "__main__":
    unittest.main()

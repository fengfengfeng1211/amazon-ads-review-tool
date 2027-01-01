# -*- coding: utf-8 -*-
"""T3 指标口径单测（快速、无数据库依赖）。

运行::

    python tests/v4/test_metrics.py
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
REPO_ROOT = HERE.parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from aoas_ads.queries import metrics as M


def row(**kwargs):
    base = {"impressions": None, "clicks": None, "spend_u": None, "sales_u": None, "orders": None}
    base.update(kwargs)
    return base


class TestMetrics(unittest.TestCase):
    def test_T06_aggregate_then_ratio(self):
        rows = [
            row(impressions=1000, clicks=20, spend_u=10_000_000, sales_u=40_000_000, orders=2),
            row(impressions=500, clicks=10, spend_u=8_000_000, sales_u=0, orders=0),
        ]
        m = M.build_metrics(rows)
        self.assertEqual(m["impressions"], {"value": 1500, "na_reason": None})
        self.assertEqual(m["clicks"], {"value": 30, "na_reason": None})
        self.assertEqual(m["orders"], {"value": 2, "na_reason": None})
        self.assertEqual(m["spend_u"], {"value": 18_000_000, "na_reason": None})
        self.assertEqual(m["sales_u"], {"value": 40_000_000, "na_reason": None})
        self.assertAlmostEqual(m["ctr"]["value"], 0.02)
        self.assertAlmostEqual(m["cvr"]["value"], 0.0666666667)
        self.assertEqual(m["cpc_u"]["value"], 600000.0)
        self.assertAlmostEqual(m["acos"]["value"], 0.45)
        self.assertAlmostEqual(m["roas"]["value"], 2.2222222222)
        for key in M.METRIC_KEYS:
            self.assertIsNone(m[key]["na_reason"], key)

    def test_A2_zero_sales_acos_undefined(self):
        m = M.build_metrics([row(impressions=500, clicks=10, spend_u=8_000_000, sales_u=0, orders=0)])
        self.assertEqual(m["acos"], {"value": None, "na_reason": "zero_denominator"})
        # ROAS = 0 / 8000000 = 0 是有效值（不是未知）；ACOS 分母为 0 未定义
        self.assertEqual(m["roas"], {"value": 0.0, "na_reason": None})
        self.assertEqual(m["cvr"], {"value": 0.0, "na_reason": None})
        self.assertEqual(m["ctr"]["value"], 0.02)
        self.assertEqual(m["cpc_u"]["value"], 800000.0)
        warnings = M.metrics_warnings(m)
        self.assertEqual([w["code"] for w in warnings], ["ZERO_SALES_WITH_SPEND"])

    def test_missing_field_never_zero(self):
        rows = [
            row(impressions=1000, clicks=20, spend_u=10_000_000, sales_u=None, orders=2),
        ]
        m = M.build_metrics(rows)
        self.assertEqual(m["sales_u"], {"value": None, "na_reason": "missing_field"})
        self.assertEqual(m["acos"], {"value": None, "na_reason": "missing_field"})
        self.assertEqual(m["roas"], {"value": None, "na_reason": "missing_field"})
        # 其它字段仍可计算，不因缺失字段变成 0
        self.assertEqual(m["spend_u"]["value"], 10_000_000)
        self.assertAlmostEqual(m["ctr"]["value"], 0.02)

    def test_partial_missing_row_marks_missing(self):
        rows = [
            row(impressions=1000, clicks=20, spend_u=1_000_000, sales_u=5_000_000, orders=1),
            row(impressions=None, clicks=10, spend_u=1_000_000, sales_u=5_000_000, orders=1),
        ]
        m = M.build_metrics(rows)
        self.assertEqual(m["impressions"], {"value": None, "na_reason": "missing_field"})
        self.assertEqual(m["ctr"], {"value": None, "na_reason": "missing_field"})
        self.assertEqual(m["clicks"]["value"], 30)

    def test_no_rows_all_no_data(self):
        m = M.build_metrics([])
        for key in M.METRIC_KEYS:
            self.assertEqual(m[key], {"value": None, "na_reason": "no_data"}, key)

    def test_zero_denominator(self):
        m = M.build_metrics([row(impressions=0, clicks=0, spend_u=0, sales_u=5_000_000, orders=0)])
        self.assertEqual(m["ctr"], {"value": None, "na_reason": "zero_denominator"})
        self.assertEqual(m["cvr"], {"value": None, "na_reason": "zero_denominator"})
        self.assertEqual(m["roas"], {"value": None, "na_reason": "zero_denominator"})
        # spend=0 / sales>0 → ACOS 0 是有效值（不是未知）
        self.assertEqual(m["acos"], {"value": 0.0, "na_reason": None})
        self.assertEqual(m["cpc_u"], {"value": None, "na_reason": "zero_denominator"})

    def test_delta_and_empty(self):
        cur = M.build_metrics([
            row(impressions=1500, clicks=30, spend_u=18_000_000, sales_u=40_000_000, orders=2),
        ])
        prev = M.build_metrics([
            row(impressions=1000, clicks=20, spend_u=10_000_000, sales_u=20_000_000, orders=1),
        ])
        delta = M.compute_delta(cur, prev)
        self.assertEqual(delta["impressions"]["value"], 500)
        self.assertAlmostEqual(delta["impressions"]["pct"], 0.5)
        self.assertAlmostEqual(delta["ctr"]["value"], 0.0)
        self.assertIsNone(delta["ctr"]["na_reason"])
        # 任一侧缺失 → 空 + 原因
        prev_missing = M.build_metrics([row(impressions=1000, clicks=20, spend_u=10_000_000, sales_u=None, orders=1)])
        delta2 = M.compute_delta(cur, prev_missing)
        self.assertIsNone(delta2["sales_u"]["value"])
        self.assertEqual(delta2["sales_u"]["na_reason"], "missing_field")
        self.assertIsNone(delta2["acos"]["value"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

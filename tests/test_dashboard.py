# -*- coding: utf-8 -*-
"""阶段二修订（v3.3）HTML 看板测试。

运行：python tests/test_dashboard.py
覆盖：目标分类、周桶聚合（最新胜出/比率重算/CPC 计算口径/去除竞价）、
     HTML 完整性（占位符替换、JSON 可解析、无外部依赖、无竞价字样、4 标签）、
     文件生成、空库、JS 语法校验（node --check）。
"""

import json
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

import dashboard_gen as dg


def make_ledger(conn):
    conn.execute(
        """
        CREATE TABLE keyword_ledger (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            period_end TEXT NOT NULL, week_bucket TEXT NOT NULL DEFAULT '',
            product_code TEXT NOT NULL DEFAULT '',
            campaign_id TEXT NOT NULL DEFAULT '', ad_group_id TEXT NOT NULL DEFAULT '',
            target TEXT NOT NULL DEFAULT '', target_type TEXT NOT NULL DEFAULT '',
            match_type TEXT NOT NULL DEFAULT '', sku_list TEXT NOT NULL DEFAULT '',
            impressions REAL, clicks REAL, ctr REAL, spend REAL, sales REAL, orders REAL,
            cvr REAL, acos REAL, cpc REAL, bid REAL, roas REAL,
            batch_id TEXT NOT NULL DEFAULT '', source_file TEXT NOT NULL DEFAULT '',
            loaded_at TEXT NOT NULL DEFAULT ''
        )
        """
    )


def add_row(conn, period, pc, target, ttype, mtype, camp="C1",
            im=1000, cl=50, sp=20.0, sa=10, od=5, bid=0.5, roas=3.0, acos=None,
            bucket=""):
    conn.execute(
        "INSERT INTO keyword_ledger (period_end, week_bucket, product_code, campaign_id, ad_group_id, "
        "target, target_type, match_type, impressions, clicks, ctr, spend, sales, orders, "
        "cvr, acos, cpc, bid, roas) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (period, bucket, pc, camp, "G1", target, ttype, mtype,
         im, cl, round(cl * 100.0 / im, 2) if im else None, sp, sa, od,
         round(od * 100.0 / cl, 2) if cl else None, acos,
         round(sp / cl, 2) if cl else None, bid, roas),
    )
    conn.commit()


class TestClassify(unittest.TestCase):
    def test_classify_target(self):
        self.assertEqual(dg.classify_target("关键词", "广泛", "sample word"), "keyword")
        self.assertEqual(dg.classify_target("商品定向", "close-match", "close-match"), "auto")
        self.assertEqual(dg.classify_target("商品定向", "", 'asin-expanded="B000000001"'), "asin")
        self.assertEqual(dg.classify_target("商品定向", "", 'category="1234567"'), "category")
        self.assertEqual(dg.classify_target("商品定向", "", 'keyword-group="category"'), "category")
        self.assertEqual(dg.classify_target("商品定向", "", "rating=4.0-5.0 category=\"x\""), "category")
        self.assertEqual(dg.classify_target("商品定向", "", "something-else"), "other")


class TestPayload(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        make_ledger(self.conn)

    def test_empty_db(self):
        payload = dg.fetch_payload(self.conn)
        self.assertEqual(payload["products"], [])
        self.assertEqual(payload["series"], {})
        self.assertEqual(payload["buckets"], [])

    def test_aggregation_and_cpc_computed(self):
        # 同一产品×关键词×匹配类型，两活动 → 求和 + 比率重算；CPC = 聚合花费÷聚合点击
        add_row(self.conn, "2026-08-05", "ABC2026", "sample word", "关键词", "广泛", camp="C1",
                im=1000, cl=40, sp=20, sa=0, od=2, bid=0.5, roas=2.5)
        add_row(self.conn, "2026-08-05", "ABC2026", "sample word", "关键词", "广泛", camp="C2",
                im=1000, cl=60, sp=40, sa=0, od=4, bid=0.7, roas=2.0)
        payload = dg.fetch_payload(self.conn)
        self.assertEqual(len(payload["products"]), 1)
        self.assertEqual(payload["products"][0]["buckets"], ["2026-W32"])
        self.assertEqual(payload["buckets"][0]["id"], "2026-W32")
        self.assertEqual(payload["buckets"][0]["start"], "2026-08-03")
        self.assertEqual(payload["buckets"][0]["end"], "2026-08-09")

        series = payload["series"]["ABC2026"]
        kw = next(s for s in series if s["k"] == "keyword")
        p1 = kw["pts"][0]
        self.assertEqual(p1["d"], "2026-W32")
        self.assertEqual(p1["im"], 2000)
        self.assertEqual(p1["cl"], 100)
        self.assertEqual(p1["sp"], 60.0)
        self.assertEqual(p1["or"], 6)
        self.assertEqual(p1["ctr"], 5.0)
        self.assertEqual(p1["cvr"], 6.0)
        self.assertEqual(p1["cpc"], 0.6)  # 计算值：60/100，非两行 cpc 平均
        self.assertAlmostEqual(p1["acos"], 46.15, places=2)
        self.assertNotIn("b", p1)  # 竞价已从看板移除

    def test_same_bucket_newest_wins(self):
        # 8.12 / 8.13 两期报表同属 2026-W33：只保留最新一期数据
        add_row(self.conn, "2026-08-12", "ABC2026", "sample word", "关键词", "广泛",
                im=1000, cl=50, sp=20, sa=0, od=2, bid=0.5, roas=2.0)
        add_row(self.conn, "2026-08-13", "ABC2026", "sample word", "关键词", "广泛",
                im=2000, cl=100, sp=50, sa=0, od=5, bid=0.6, roas=2.0)
        payload = dg.fetch_payload(self.conn)
        self.assertEqual(payload["buckets"][0]["id"], "2026-W33")
        kw = next(s for s in payload["series"]["ABC2026"] if s["k"] == "keyword")
        self.assertEqual(len(kw["pts"]), 1)
        self.assertEqual(kw["pts"][0]["sp"], 50.0)  # 最新胜出
        self.assertEqual(kw["pts"][0]["cl"], 100)

    def test_bucket_fallback_from_period_end(self):
        # week_bucket 列为空（存量库迁移前）→ 由 period_end 计算
        add_row(self.conn, "2026-08-13", "ABC2026", "w", "关键词", "广泛", bucket="")
        payload = dg.fetch_payload(self.conn)
        self.assertEqual(payload["buckets"][0]["id"], "2026-W33")

    def test_zero_click_series_kept_in_payload(self):
        # 零点击词保留在 payload（前端过滤），数据不丢
        add_row(self.conn, "2026-08-13", "ABC2026", "zero word", "关键词", "广泛",
                im=100, cl=0, sp=0, sa=0, od=0, bid=0.5)
        payload = dg.fetch_payload(self.conn)
        kw = next(s for s in payload["series"]["ABC2026"] if s["k"] == "keyword")
        self.assertEqual(kw["pts"][0]["cl"], 0)

    def test_asin_category_classify_in_payload(self):
        add_row(self.conn, "2026-08-13", "ABC2026", 'asin-expanded="B000000001"', "商品定向", "")
        add_row(self.conn, "2026-08-13", "ABC2026", 'category="1234567"', "商品定向", "")
        payload = dg.fetch_payload(self.conn)
        kinds = sorted(s["k"] for s in payload["series"]["ABC2026"])
        self.assertEqual(kinds, ["asin", "category"])

    def test_unrecognized_product_kept(self):
        add_row(self.conn, "2026-08-13", "", "x", "关键词", "广泛")
        payload = dg.fetch_payload(self.conn)
        self.assertEqual(payload["products"][0]["c"], "未识别")


class TestHtml(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        make_ledger(self.conn)
        add_row(self.conn, "2026-08-12", "ABC2026", "sample word", "关键词", "广泛",
                im=1000, cl=50, sp=20, sa=0, od=2, bid=0.5, roas=2.0)
        add_row(self.conn, "2026-08-13", "ABC2026", "sample word", "关键词", "广泛",
                im=2000, cl=100, sp=50, sa=0, od=5, bid=0.6, roas=2.0)
        self.payload = dg.fetch_payload(self.conn)
        self.html = dg.build_html(self.payload)

    def test_no_placeholder_left(self):
        for ph in ("__CSS__", "__CHARTJS__", "__JS__", "__DATA__", "__GEN_TIME__", "__DB_SOURCE__"):
            self.assertNotIn(ph, self.html)

    def test_json_block_parses(self):
        m = re.search(r"const DATA = (\{.*?\});", self.html, re.S)
        self.assertIsNotNone(m)
        data = json.loads(m.group(1))
        self.assertEqual(data["buckets"][0]["id"], "2026-W33")
        self.assertEqual(data["products"][0]["c"], "ABC2026")

    def test_chartjs_inlined_and_offline(self):
        self.assertIn("window.Chart", self.html)
        self.assertNotIn("cdn.jsdelivr", self.html)
        self.assertNotIn("<script src=", self.html)
        self.assertNotIn("<link rel=", self.html)

    def test_v33_ui(self):
        # 4 标签、无竞价字样、卡片改名、累计CPC
        for label in ("产品概览", "关键词追踪", "自动广告", "商品定向"):
            self.assertIn(label, self.html)
        self.assertNotIn("历史竞价", self.html)
        self.assertNotIn("最新竞价", self.html)
        self.assertIn("历史关键词数", self.html)
        self.assertIn("历史定向数", self.html)
        self.assertIn("累计CPC", self.html)
        self.assertIn("显示零点击词", self.html)
        self.assertNotIn("竞价", self.html)  # 看板不再出现任何竞价概念

    def test_empty_db_html(self):
        conn = sqlite3.connect(":memory:")
        make_ledger(conn)
        html = dg.build_html(dg.fetch_payload(conn))
        self.assertIn("词库暂无数据", html)

    def test_generate_dashboard_writes_file(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            out = dg.generate_dashboard(":memory:", tmp)  # 内存库无表 → 空态看板
            self.assertTrue(out.exists())
            self.assertTrue(out.name.startswith("dashboard_"))
            self.assertTrue(out.name.endswith(".html"))
            text = out.read_text(encoding="utf-8")
            self.assertIn("词库暂无数据", text)
            self.assertIn("window.Chart", text)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TestJsSyntax(unittest.TestCase):
    def test_app_js_and_chartjs_syntax(self):
        html = dg.build_html(dg._empty_payload())
        scripts = re.findall(r"<script>\s*(.*?)</script>", html, re.S)
        self.assertGreaterEqual(len(scripts), 2)
        tmp = Path(tempfile.mkdtemp())
        try:
            for i, js in enumerate(scripts):
                f = tmp / ("s%d.js" % i)
                f.write_text(js, encoding="utf-8")
                r = subprocess.run(
                    ["node", "--check", str(f)],
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                )
                self.assertEqual(r.returncode, 0, "JS 语法错误: %s" % r.stderr[:500])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)

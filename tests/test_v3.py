# -*- coding: utf-8 -*-
"""v3.0 阶段一（WP0-WP3）自动化测试。

运行：python tests/test_v3.py
覆盖：关键词归一化、产品代码解析、周期解析、词库灌库/去重、命中记录、
     重复投放/复活词查询、动作清单/上传文件行重写等核心逻辑。
"""

import importlib.util
import shutil
import sqlite3
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))  # 主脚本 import dashboard_gen（阶段二）需要


def _load_tool():
    spec = importlib.util.spec_from_file_location("ads_tool", BASE_DIR / "广告复盘标记工具.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


tool = _load_tool()


def make_values(rows):
    """把 [{列号: 值, 'pc': 产品代码}] 转成工具所需的 values 字典。"""
    n = len(rows)
    keys = list(tool.LEDGER_COLS) + [1, 3, 9, 11, 13, 14]
    values = {k: [None] * n for k in keys}
    values["product_code"] = ["ABC2026"] * n
    for i, row in enumerate(rows):
        for k, v in row.items():
            if k == "pc":
                values["product_code"][i] = v
            else:
                values[k][i] = v
    return values


def make_settings(ref="default"):
    if ref == "default":
        ref = date(2026, 8, 10)
    return {
        "_ref_date": ref,
        "广告活动名称分隔符": "-",
        "产品代码段序号": 2,
        "N列兜底": False,
        "新品期天数上限": 30,
        "成长期天数上限": 90,
    }


def kw_row(ac="Sample Word", match="广泛", g="G1", d="C1", bid=0.4,
           imp=100, clk=10, ctr=10.0, spend=5.0, orders=1, pc="ABC2026"):
    return {
        1: "关键词", 3: d, 4: g, 28: ac, 31: match, 27: bid,
        43: imp, 44: clk, 45: ctr, 46: spend, 47: 0.0, 48: orders,
        50: 2.0, 51: 20.0, 52: 0.5, "pc": pc,
    }


class TestCoreLogic(unittest.TestCase):
    def test_normalize_keyword(self):
        self.assertEqual(tool.normalize_keyword('  "sample item"  '), "sample item")
        self.assertEqual(tool.normalize_keyword("+sample +word"), "sample word")
        self.assertEqual(tool.normalize_keyword("  Sample   Word  "), "sample word")
        self.assertEqual(tool.normalize_keyword(None), "")

    def test_parse_product_code(self):
        self.assertEqual(tool.parse_product_code("SAL-ABC2026-女-A-宽泛", "-", 2), "ABC2026")
        self.assertEqual(tool.parse_product_code("SAL-ABC2026_GR-女-M-BR0.7", "-", 2), "ABC2026")
        self.assertEqual(tool.parse_product_code("SAL-XYZ20030-女-M-BR", "-", 2), "XYZ20030")
        self.assertIsNone(tool.parse_product_code("随便名称", "-", 2))
        self.assertIsNone(tool.parse_product_code(None, "-", 2))

    def test_parse_period_end(self):
        s = make_settings()
        self.assertEqual(tool.parse_period_end("6.11~8.10广告报表.xlsx", s), date(2026, 8, 10))
        self.assertEqual(tool.parse_period_end("无周期文件名.xlsx", s), date(2026, 8, 10))
        s2 = make_settings(ref=None)
        self.assertIsNone(tool.parse_period_end("无周期文件名.xlsx", s2))


class TestLedgerDb(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ledger_test_"))
        self.old_dir, self.old_path = tool.LEDGER_DIR, tool.LEDGER_PATH
        tool.LEDGER_DIR = self.tmp / "data"
        tool.LEDGER_PATH = tool.LEDGER_DIR / "keyword_ledger.db"
        self.conn = tool.init_ledger_db()

    def tearDown(self):
        self.conn.close()
        tool.LEDGER_DIR, tool.LEDGER_PATH = self.old_dir, self.old_path
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_insert_and_dedup(self):
        rows = [
            kw_row(),
            kw_row(ac="+sample +word", g="G2", d="C2"),
            {1: "商品广告", 3: "C1", 4: "G1", 21: "ABC2026_LP_M"},
            {1: "商品广告", 3: "C1", 4: "G1", 21: "ABC2026_LP_L"},
            {1: "商品定向", 3: "C3", 4: "G3", 35: 'asin-expanded="B000000002"', 43: 50, 44: 2, 46: 1.0, 48: 0},
        ]
        rows[0][53] = 2.5  # 商品定向示例带 ROAS
        values = make_values(rows)
        row_numbers = list(range(2, 2 + len(rows)))
        settings = make_settings()
        ledger_rows = tool.collect_ledger_rows(
            values, row_numbers, settings, "6.11~8.10广告报表.xlsx", "B1"
        )
        self.assertIsNotNone(ledger_rows)
        self.assertEqual(len(ledger_rows), 3)  # 关键词2 + 商品定向1，商品广告不入库
        self.assertEqual(tool.insert_ledger_rows(self.conn, ledger_rows), 3)
        self.assertEqual(tool.insert_ledger_rows(self.conn, ledger_rows), 0)  # 重跑零新增
        total = self.conn.execute("SELECT COUNT(*) FROM keyword_ledger").fetchone()[0]
        self.assertEqual(total, 3)
        # 归一化 + SKU 列表传播
        r = self.conn.execute(
            "SELECT target, sku_list, product_code FROM keyword_ledger WHERE target='sample word'"
        ).fetchone()
        self.assertEqual(r[1], "ABC2026_LP_L|ABC2026_LP_M")
        self.assertEqual(r[2], "ABC2026")
        r2 = self.conn.execute(
            "SELECT target, match_type FROM keyword_ledger WHERE target_type='商品定向'"
        ).fetchone()
        self.assertEqual(r2, ('asin-expanded="B000000002"', ""))
        self.assertEqual(
            self.conn.execute(
                "SELECT roas, batch_id FROM keyword_ledger WHERE target='sample word'"
            ).fetchone(),
            (2.5, "B1"),
        )

    def test_queries(self):
        settings = make_settings()
        rows = [
            kw_row(ac="shared word", d="C1", g="G1"),
            kw_row(ac="shared word", d="C2", g="G2"),
            kw_row(ac="unique word", d="C3", g="G3"),
        ]
        values = make_values(rows)
        ledger_rows = tool.collect_ledger_rows(values, list(range(2, 2 + len(rows))), settings, "6.11~8.10广告报表.xlsx")
        tool.insert_ledger_rows(self.conn, ledger_rows)
        repeat = tool.run_repeat_query(self.conn, "2026-08-10")
        self.assertEqual(len(repeat), 1)
        self.assertEqual(repeat[0][1], "ABC2026")
        self.assertEqual(repeat[0][2], "shared word")
        # 复活词：本期暂停 + 上期暂停
        now = "2026-08-10 00:00:00"
        hits = [
            ("2026-08-10", "2026-W33", "ABC2026", "C1", "G1", "shared word", "关键词", "广泛", "暂停", "规则1a", "B1", "f1", now),
            ("2026-08-10", "2026-W33", "ABC2026", "C1", "G1", "other", "关键词", "广泛", "降低竞价", "规则2", "B1", "f1", now),
            ("2026-06-10", "2026-W24", "ABC2026", "C9", "G9", "shared word", "关键词", "广泛", "暂停", "历史回填", "B2", "f2", now),
            ("2026-06-10", "2026-W24", "ABC2026", "C9", "G9", "old word", "关键词", "广泛", "暂停", "历史回填", "B2", "f2", now),
        ]
        tool.insert_hits(self.conn, hits)
        res = tool.run_resurrection_query(self.conn, "2026-08-10")
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0][2], "shared word")
        self.assertEqual(res[0][5], "2026-W24")

    def test_undo_batch(self):
        settings = make_settings()
        v1 = make_values([kw_row(ac="word a", d="C1", g="G1")])
        r1 = tool.collect_ledger_rows(v1, list(range(2, 3)), settings, "6.11~8.10广告报表.xlsx", "B1")
        self.assertEqual(tool.insert_ledger_rows(self.conn, r1), 1)
        v2 = make_values([kw_row(ac="word b", d="C2", g="G2")])
        r2 = tool.collect_ledger_rows(v2, list(range(2, 3)), settings, "6.11~8.10广告报表.xlsx", "B2")
        self.assertEqual(tool.insert_ledger_rows(self.conn, r2), 1)
        tool.log_import(self.conn, "B1", "2026-08-10", "f1", 1, 0)
        tool.log_import(self.conn, "B2", "2026-08-10", "f2", 1, 0)
        res = tool.undo_ledger(self.conn, "B1")
        self.assertEqual(res[1], 1)
        self.assertEqual(
            self.conn.execute("SELECT target FROM keyword_ledger").fetchone()[0], "word b"
        )
        res2 = tool.undo_ledger(self.conn, None)  # 撤销最近一次
        self.assertEqual(res2[0], "B2")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM keyword_ledger").fetchone()[0], 0)


class TestOutputBuilders(unittest.TestCase):
    def test_compute_suggested_bid_direction(self):
        self.assertEqual(tool.compute_suggested_bid(0.4, 20, "降低竞价"), 0.32)  # 0.4*0.8
        self.assertEqual(tool.compute_suggested_bid(0.4, 10, "降低竞价"), 0.36)  # 0.4*0.9
        self.assertEqual(tool.compute_suggested_bid(0.4, 10, "提高竞价"), 0.44)  # 0.4*1.1
        self.assertIsNone(tool.compute_suggested_bid(0.4, 10, "暂停"))
        self.assertIsNone(tool.compute_suggested_bid(None, 10, "提高竞价"))
        self.assertIsNone(tool.compute_suggested_bid(0.4, None, "提高竞价"))

    def test_rewrite_combined_row(self):
        style_map = {(0, "FFC7CE"): 5}
        row = (
            b'<row r="123" spans="1:54">'
            b'<c r="A123" s="0"><v>1</v></c>'
            b'<c r="C123" s="0"><v>0</v></c>'
            b'<c r="R123" s="0"><v>0</v></c>'
            b'<c r="AB123" s="0"><v>0.4</v></c>'
            b"</row>"
        )
        out = tool.rewrite_combined_row(row, 2, "FFC7CE", style_map, "BB", True, "已暂停", 0.44)
        self.assertIn("更新".encode("utf-8"), out)
        self.assertIn("已暂停".encode("utf-8"), out)
        self.assertIn(b"<v>0.44</v>", out)
        self.assertIn(b's="5"', out)
        self.assertNotIn(b"123", out)

    def test_rewrite_combined_row_no_prefill(self):
        style_map = {(0, "DDEBF7"): 6}
        row = b'<row r="9"><c r="A9" s="0"><v>1</v></c><c r="R9" s="0"><v>0</v></c></row>'
        out = tool.rewrite_combined_row(row, 2, "DDEBF7", style_map, "BB", False, None, None)
        self.assertNotIn("更新".encode("utf-8"), out)
        self.assertNotIn("已暂停".encode("utf-8"), out)
        self.assertIn(b"<v>1</v>", out)

    def test_collect_action_rows_suggested_bid(self):
        rows = [
            kw_row(ac="sample word", bid=0.4),
            kw_row(ac="other word", bid=None),
            {1: "商品广告", 3: "C1", 4: "G1", "pc": "ABC2026"},
        ]
        values = make_values(rows)
        analyzed_idx = [0, 1, 2]
        actions = ["降低竞价", "暂停", "暂停"]
        rule_ids = ["规则2", "规则1a", "规则4"]
        per_rule = [{"rid": "规则2", "adj": 10}, {"rid": "规则1a", "adj": None}, {"rid": "规则4", "adj": None}]
        out = tool.collect_action_rows(
            values, list(range(2, 5)), make_settings(), analyzed_idx,
            actions, rule_ids, per_rule, date(2026, 8, 10)
        )
        self.assertEqual(len(out), 3)
        self.assertEqual(out[0][9], 0.4)
        self.assertEqual(out[0][10], 0.36)  # 降低竞价 10%：0.4 * 0.90
        self.assertEqual(out[1][9], "")
        self.assertEqual(out[2][9], "")  # 商品广告行无竞价


class TestWeekBucket(unittest.TestCase):
    def test_week_bucket_of(self):
        from datetime import date as d
        self.assertEqual(tool.week_bucket_of(d(2026, 8, 10)), "2026-W33")  # 周一
        self.assertEqual(tool.week_bucket_of(d(2026, 8, 13)), "2026-W33")  # 周四
        self.assertEqual(tool.week_bucket_of(d(2026, 8, 16)), "2026-W33")  # 周日
        self.assertEqual(tool.week_bucket_of(d(2026, 8, 17)), "2026-W34")  # 下周一
        self.assertEqual(tool.week_bucket_of(d(2026, 12, 28)), "2026-W53")  # 年末
        self.assertEqual(tool.week_bucket_of(d(2027, 1, 4)), "2027-W01")   # 跨年
        self.assertEqual(tool.week_bucket_of(None), "")

    def test_week_bucket_range(self):
        from datetime import date as d
        self.assertEqual(tool.week_bucket_range("2026-W33"), (d(2026, 8, 10), d(2026, 8, 16)))
        self.assertEqual(tool.week_bucket_range("2026-W53"), (d(2026, 12, 28), d(2027, 1, 3)))
        self.assertEqual(tool.week_bucket_range("2027-W01"), (d(2027, 1, 4), d(2027, 1, 10)))

    def test_format_bucket_label(self):
        self.assertEqual(tool.format_bucket_label("2026-W33"), "2026-W33（8.10~8.16）")
        self.assertEqual(tool.format_bucket_label(""), "")

    def test_parse_period_range(self):
        s = make_settings()
        from datetime import date as d
        self.assertEqual(tool.parse_period_range("8.06~8.13广告报表.xlsx", s), (d(2026, 8, 6), d(2026, 8, 13)))
        self.assertEqual(tool.parse_period_range("无周期.xlsx", s), (None, None))


class TestSkuCorrection(unittest.TestCase):
    def test_extract_sku_prefixes(self):
        self.assertEqual(tool.extract_sku_prefixes("ABC2026_N_L|ABC2042_3E_S"), ["ABC2026", "ABC2042"])
        self.assertEqual(tool.extract_sku_prefixes(""), [])
        self.assertEqual(tool.extract_sku_prefixes("乱码SKU|另一个"), [])

    def test_sku_majority_code(self):
        self.assertEqual(tool.sku_majority_code("ABC2026_A|ABC2026_B|ABC2028_X"), "ABC2026")
        self.assertEqual(tool.sku_majority_code("ABC2026_A|ABC2028_X"), None)  # 无严格多数
        self.assertEqual(tool.sku_majority_code(""), None)

    def _make_values_with_group(self):
        # 商品广告行提供组 G1 的 SKU（ABC2026_*），关键词行广告活动名称解析出 ABC20260
        rows = [
            {1: "商品广告", 3: "C1", 4: "G1", 21: "ABC2026_A", 9: "SAL-ABC20260-女", 11: "SAL-ABC20260-女"},
            {1: "关键词", 3: "C1", 4: "G1", 9: "SAL-ABC20260-女", 11: "SAL-ABC20260-女",
             28: "word a", 31: "广泛"},
        ]
        values = make_values(rows)
        rn = list(range(2, 2 + len(rows)))
        tool.enrich_derived(values, rn, make_settings())
        return values, rn

    def test_correct_by_sku_majority(self):
        values, rn = self._make_values_with_group()
        self.assertEqual(values["product_code"][1], "ABC20260")  # 解析码（错的）
        stats = tool.correct_product_codes(values, rn)
        self.assertEqual(values["product_code"][0], "ABC2026")  # 商品广告行按自身 SKU
        self.assertEqual(values["product_code"][1], "ABC2026")  # 关键词行按组 SKU
        self.assertIn(("ABC20260", "ABC2026"), stats)

    def test_mapping_priority_and_protection(self):
        values, rn = self._make_values_with_group()
        # 显式映射优先于 SKU
        stats = tool.correct_product_codes(values, rn, {"ABC20260": "ABC2028"})
        self.assertEqual(values["product_code"][1], "ABC2028")
        self.assertIn(("ABC20260", "ABC2028"), stats)
        # A→A 保护
        values, rn = self._make_values_with_group()
        tool.correct_product_codes(values, rn, {"ABC20260": "ABC20260"})
        self.assertEqual(values["product_code"][1], "ABC20260")
        # A→空 归未识别
        values, rn = self._make_values_with_group()
        tool.correct_product_codes(values, rn, {"ABC20260": ""})
        self.assertEqual(values["product_code"][1], "未识别")

    def test_no_sku_fallback_keeps_parsed(self):
        rows = [{1: "关键词", 3: "C1", 4: "GX", 9: "SAL-XYZ2003-女", 11: "SAL-XYZ2003-女",
                 28: "word a", 31: "广泛"}]
        values = make_values(rows)
        rn = list(range(2, 3))
        tool.enrich_derived(values, rn, make_settings())
        tool.correct_product_codes(values, rn)
        self.assertEqual(values["product_code"][0], "XYZ2003")  # 无 SKU → 保持解析码


class TestV33Ledger(unittest.TestCase):
    """v3.3：周桶写入/迁移/最新胜出 + --repair 幂等 + 设置开关。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ledger_v33_"))
        self.old_dir, self.old_path = tool.LEDGER_DIR, tool.LEDGER_PATH
        self.old_cfg = tool.CONFIG_PATH
        tool.LEDGER_DIR = self.tmp / "data"
        tool.LEDGER_PATH = tool.LEDGER_DIR / "keyword_ledger.db"
        tool.CONFIG_PATH = self.tmp / "config.xlsx"
        self.conn = tool.init_ledger_db()

    def tearDown(self):
        self.conn.close()
        tool.LEDGER_DIR, tool.LEDGER_PATH = self.old_dir, self.old_path
        tool.CONFIG_PATH = self.old_cfg
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _insert_raw(self, period, product, target, ttype, mtype, camp="C1", group="G1",
                    imp=100, clk=10, spend=5.0, orders=0, roas=None, acos=None, bucket=None):
        self.conn.execute(
            "INSERT INTO keyword_ledger (period_end, week_bucket, product_code, campaign_id, "
            "ad_group_id, target, target_type, match_type, impressions, clicks, ctr, spend, "
            "sales, orders, cvr, acos, cpc, bid, roas) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (period, bucket or "", product, camp, group, target, ttype, mtype,
             imp, clk, round(clk * 100.0 / imp, 2) if imp else None, spend, 0, orders,
             round(orders * 100.0 / clk, 2) if clk else None, acos,
             round(spend / clk, 2) if clk else None, None, roas),
        )
        self.conn.commit()

    def test_collect_rows_include_week_bucket(self):
        rows = [kw_row(ac="word w", d="C1", g="G1")]
        values = make_values(rows)
        ledger_rows = tool.collect_ledger_rows(
            values, list(range(2, 3)), make_settings(), "8.06~8.13广告报表.xlsx", "B1"
        )
        self.assertEqual(ledger_rows[0][1], "2026-W33")
        tool.insert_ledger_rows(self.conn, ledger_rows)
        got = self.conn.execute(
            "SELECT week_bucket FROM keyword_ledger WHERE target='word w'"
        ).fetchone()[0]
        self.assertEqual(got, "2026-W33")

    def test_migration_backfills_legacy_rows(self):
        self._insert_raw("2026-08-12", "ABC2026", "w1", "关键词", "广泛", bucket="")
        n = tool.backfill_week_buckets(self.conn)
        self.assertGreaterEqual(n, 1)
        self.assertEqual(
            self.conn.execute("SELECT week_bucket FROM keyword_ledger WHERE target='w1'").fetchone()[0],
            "2026-W33",
        )
        self.assertEqual(tool.backfill_week_buckets(self.conn), 0)  # 幂等

    def test_repeat_query_newest_wins_same_bucket(self):
        # C1 同一锚点两期报表（同周桶），应只取 8.13 最新一期；C2 触发重复投放
        self._insert_raw("2026-08-12", "ABC2026", "w", "关键词", "广泛", camp="C1",
                         imp=100, clk=2, spend=10.0)
        self._insert_raw("2026-08-13", "ABC2026", "w", "关键词", "广泛", camp="C1",
                         imp=300, clk=6, spend=30.0)
        self._insert_raw("2026-08-13", "ABC2026", "w", "关键词", "广泛", camp="C2",
                         imp=500, clk=10, spend=50.0)
        tool.backfill_week_buckets(self.conn)  # 模拟存量迁移：补周桶
        repeat = tool.run_repeat_query(self.conn, "2026-08-13")
        self.assertEqual(len(repeat), 1)
        self.assertEqual(repeat[0][0], "2026-W33")
        self.assertEqual(repeat[0][5], 2)       # 涉及活动数
        self.assertEqual(repeat[0][8], 16)      # 点击 = 6 + 10（8.12 旧期被最新胜出剔除）
        self.assertEqual(repeat[0][10], 80.0)   # 花费 = 30 + 50
        self.assertEqual(len(repeat[0]), 16)    # 无平均竞价列

    def test_repair_idempotent(self):
        # 错误产品码 + 空周桶的历史行
        self.conn.execute(
            "INSERT INTO keyword_ledger (period_end, week_bucket, product_code, campaign_id, "
            "ad_group_id, target, target_type, match_type, sku_list, impressions, clicks, spend) "
            "VALUES ('2026-08-12','','ABC20260','C1','G1','w','关键词','广泛',"
            "'ABC2026_A|ABC2026_B', 100, 10, 5.0)"
        )
        self.conn.commit()
        stats = tool.repair_ledger()
        self.assertIn(("ABC20260", "ABC2026"), stats)
        row = self.conn.execute(
            "SELECT product_code, week_bucket FROM keyword_ledger WHERE target='w'"
        ).fetchone()
        self.assertEqual(row, ("ABC2026", "2026-W33"))
        stats2 = tool.repair_ledger()  # 幂等：第二次零修正
        self.assertEqual(sum(stats2.values()), 0)

    def test_dashboard_switch_settings(self):
        tool.create_default_config(tool.CONFIG_PATH)
        s = tool.load_settings()
        self.assertIs(s["生成HTML看板"], False)  # 默认否
        import openpyxl
        wb = openpyxl.load_workbook(tool.CONFIG_PATH)
        ws = wb["设置"]
        for row in ws.iter_rows(min_row=2):
            if row[0].value == "生成HTML看板":
                row[1].value = "是"
        wb.save(tool.CONFIG_PATH)
        wb.close()
        self.assertIs(tool.load_settings()["生成HTML看板"], True)
        # 非法值报错
        wb = openpyxl.load_workbook(tool.CONFIG_PATH)
        ws = wb["设置"]
        for row in ws.iter_rows(min_row=2):
            if row[0].value == "生成HTML看板":
                row[1].value = "可能"
        wb.save(tool.CONFIG_PATH)
        wb.close()
        with self.assertRaises(tool.UserError):
            tool.load_settings()
        # 旧 config 升级：删除该行后 ensure_config_assets 应补回
        wb = openpyxl.load_workbook(tool.CONFIG_PATH)
        ws = wb["设置"]
        for row in ws.iter_rows(min_row=2):
            if row[0].value == "生成HTML看板":
                ws.delete_rows(row[0].row, 1)
        wb.save(tool.CONFIG_PATH)
        wb.close()
        tool.ensure_config_assets()
        wb = openpyxl.load_workbook(tool.CONFIG_PATH)
        ws = wb["设置"]
        keys = {r[0].value for r in ws.iter_rows(min_row=2) if r[0].value}
        has_mapping = "产品代码映射" in wb.sheetnames
        wb.close()
        self.assertIn("生成HTML看板", keys)
        self.assertTrue(has_mapping)


if __name__ == "__main__":
    unittest.main(verbosity=2)

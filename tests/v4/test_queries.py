# -*- coding: utf-8 -*-
"""T3 查询服务数值/口径测试（合成 SQLite 数据，隔离临时目录）。

覆盖：T06 汇总与比率、T07 近 7 天/任意两期/产品级与子体/价值分层、T08 在投状态与多活动、
自动广告/商品定向独立汇总、重点词与查询口径。

运行::

    python tests/v4/test_queries.py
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

from conftest import IsolatedAppTestCase  # noqa: E402
from aoas_ads.db.bootstrap import initialize_database  # noqa: E402
from aoas_ads.db.connection import connect  # noqa: E402
from aoas_ads.db.settings import all_settings  # noqa: E402
from aoas_ads.queries import inservice as inservice_mod  # noqa: E402
from aoas_ads.queries import keywords as keywords_mod  # noqa: E402
from aoas_ads.queries import metrics as metrics_mod  # noqa: E402
from aoas_ads.queries import overview as overview_mod  # noqa: E402
from aoas_ads.queries import ranks as ranks_mod  # noqa: E402
from aoas_ads.queries import tracked as tracked_mod  # noqa: E402
from aoas_ads.api.errors import ApiError  # noqa: E402

SCOPE_ID = "S_DEMO01"
D_NOISE = "noise term"


def money(value):
    if value is None:
        return None
    return int(round(float(value) * 1_000_000))


class FakeCtx:
    def __init__(self, test):
        self.config = test.config
        self.clock = test.clock

    def open_db(self, *, read_only=False):
        return connect(self.config.db_path, read_only=read_only)


class QueryTestCase(IsolatedAppTestCase):
    def setUp(self):
        super().setUp()
        initialize_database(self.config, clock=self.clock)
        self._counter = 0
        self._src = {}
        self.add_scope(SCOPE_ID, "DEMO01")

    # ---- seeding helpers ----
    def _next_id(self, prefix):
        self._counter += 1
        return f"{prefix}{self._counter:04d}"

    def _execute(self, sql, params=()):
        conn = connect(self.config.db_path)
        try:
            conn.execute(sql, params)
        finally:
            conn.close()

    def query(self, sql, params=()):
        conn = connect(self.config.db_path, read_only=True)
        try:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()

    def add_scope(self, scope_id, product, store="DEMO", market="US", currency="USD", tz="Asia/Shanghai"):
        self._execute(
            "INSERT OR IGNORE INTO scope (id, store, market, product, currency, tz, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (scope_id, store, market, product, currency, tz, self.clock()),
        )

    def add_snapshot(self, series, start_day, end_day, scope_id=SCOPE_ID, days=None, attribution=None,
                     coverage="full", active=1, observed_at=None):
        if days is None:
            from datetime import date

            days = 1 + (date.fromisoformat(end_day) - date.fromisoformat(start_day)).days
        if attribution is None:
            attribution = "7d" if series == "ads" else ""
        batch_id = self._next_id("B")
        self._execute(
            "INSERT INTO batch (id, kind, file_hash, logical_name, blob_key, imported_at, parser_ver, mapping_json, state, revoked_at, row_count, duplicate_of, idempotency_key) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', NULL, 0, NULL, NULL)",
            (batch_id, series, "hash_" + batch_id, f"seed_{series}.xlsx", "seed.xlsx", self.clock(), "seed", "{}"),
        )
        snap_id = self._next_id("P")
        revision = len(self.query("SELECT 1 FROM snapshot WHERE scope_id=? AND series=? AND start_day=? AND end_day=? AND attribution=? AND coverage=?",
                                  (scope_id, series, start_day, end_day, attribution, coverage))) + 1
        self._execute(
            "INSERT INTO snapshot (id, batch_id, scope_id, series, start_day, end_day, days, observed_at, attribution, coverage, revision, active, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (snap_id, batch_id, scope_id, series, start_day, end_day, days, observed_at, attribution, coverage, revision, active, self.clock()),
        )
        return snap_id

    def add_ad_row(self, snap, *, entity="关键词", term=None, raw_term=None, campaign_id="C1", campaign_name="C1",
                   group_id="G1", group_name="Group1", target_id=None, target_name=None, match_type=None,
                   state="已启用", target_kind=None, impressions=None, clicks=None, spend=None, sales=None,
                   orders=None, bid=None, sku=None):
        src_row = self._src.get(snap, 1)
        self._src[snap] = src_row + 1
        if target_id is None:
            target_id = self._next_id("T")
        self._execute(
            "INSERT INTO ad_row (id, snap, src_row, entity, campaign_id, campaign_name, group_id, group_name, target_id, target_name, "
            "sku, sku_list_json, asin, raw_term, term, match_type, target_kind, state, bid_u, impressions, clicks, spend_u, sales_u, orders, raw_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '{}')",
            (
                self._next_id("R"), snap, src_row, entity, campaign_id, campaign_name, group_id, group_name,
                target_id, target_name if target_name is not None else (raw_term or term), sku, "[]",
                raw_term if raw_term is not None else term, term, match_type, target_kind, state, money(bid),
                impressions, clicks, money(spend), money(sales), orders,
            ),
        )

    def add_campaign_row(self, snap, campaign_id, campaign_name, metrics, entity="广告活动", group_id=None):
        impressions, clicks, spend, sales, orders = metrics
        self.add_ad_row(
            snap, entity=entity, campaign_id=campaign_id, campaign_name=campaign_name, group_id=group_id,
            impressions=impressions, clicks=clicks, spend=spend, sales=sales, orders=orders, state="已启用",
        )

    def add_rank(self, snap, term, position=None, *, status="ranked", variant="", label=None, detail=None,
                 aba_rank=43000, weekly_volume=1200, organic_share=0.12, total_share=0.2, sp_rank=12,
                 sp_campaign="SP-DEMO", suggested_bid_u=1_100_000, click_cvr=0.08, competition="低"):
        self._execute(
            "INSERT INTO rank_day (snap, term, label, variant, position, status, detail, translation, organic_share, total_share, "
            "weekly_volume, aba_rank, sp_rank, sp_campaign, suggested_bid_u, click_cvr, competition, extra_json, src_row) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, '{}', ?)",
            (
                snap, term, label if label is not None else term, variant, position, status,
                detail if detail is not None else (f"第{position}名" if position else ""),
                organic_share, total_share, weekly_volume, aba_rank, sp_rank, sp_campaign,
                suggested_bid_u, click_cvr, competition, self._src.get(snap, 1) + 1000,
            ),
        )

    def add_tracked(self, term, *, tag="重点", label=None, enabled=True, note="", since_day=None, until_day=None, scope_id=SCOPE_ID):
        self._execute(
            "INSERT OR REPLACE INTO tracked (scope_id, term, tag, label, enabled, note, since_day, until_day, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (scope_id, term, tag, label if label is not None else term, 1 if enabled else 0, note, since_day, until_day, self.clock()),
        )

    def read_conn(self):
        return connect(self.config.db_path, read_only=True)


class TestT06OverviewAndKeywords(QueryTestCase):
    def setUp(self):
        super().setUp()
        # 2027-01-03 单日：C1 + C2，活动层合计 1500/30/18/40/2
        self.snap_d = self.add_snapshot("ads", "2027-01-03", "2027-01-03")
        self.add_campaign_row(self.snap_d, "C1", "C1", (1000, 20, 10, 40, 2))
        self.add_campaign_row(self.snap_d, "C2", "C2", (500, 10, 8, 0, 0))
        self.add_ad_row(self.snap_d, term="demo term", raw_term="demo term", campaign_id="C1", match_type="精准",
                        impressions=1000, clicks=20, spend=10, sales=40, orders=2, bid=1.0)
        self.add_ad_row(self.snap_d, term="demo term", raw_term="DEMO TERM", campaign_id="C2", match_type="广泛",
                        impressions=500, clicks=10, spend=8, sales=0, orders=0, bid=0.8)
        # 2027-01-02 单日对比：1000/20/10/20/1
        self.snap_prev = self.add_snapshot("ads", "2027-01-02", "2027-01-02")
        self.add_campaign_row(self.snap_prev, "C1", "C1", (1000, 20, 10, 20, 1))
        self.add_ad_row(self.snap_prev, term="demo term", raw_term="demo term", campaign_id="C1", match_type="精准",
                        impressions=1000, clicks=20, spend=10, sales=20, orders=1, bid=1.0)

    def test_overview_totals_layer_and_ratios_T06(self):
        conn = self.read_conn()
        try:
            result = overview_mod.query_overview(conn, scope_id=SCOPE_ID, day="2027-01-03")
        finally:
            conn.close()
        self.assertEqual(result["day"], "2027-01-03")
        self.assertEqual(result["window"]["days"], 1)
        self.assertEqual(result["window"]["snapshot_id"], self.snap_d)
        self.assertEqual(result["layer"], "campaign")
        totals = result["totals"]
        self.assertEqual(totals["impressions"]["value"], 1500)
        self.assertEqual(totals["clicks"]["value"], 30)
        self.assertEqual(totals["spend_u"]["value"], 18_000_000)
        self.assertEqual(totals["sales_u"]["value"], 40_000_000)
        self.assertEqual(totals["orders"]["value"], 2)
        self.assertAlmostEqual(totals["ctr"]["value"], 0.02)
        self.assertAlmostEqual(totals["cvr"]["value"], 0.0666666667)
        self.assertEqual(totals["cpc_u"]["value"], 600000.0)
        self.assertAlmostEqual(totals["acos"]["value"], 0.45)
        self.assertAlmostEqual(totals["roas"]["value"], 2.2222222222)
        self.assertEqual(result["available"]["days"], ["2027-01-02", "2027-01-03"])
        self.assertIn({"start_day": "2027-01-03", "end_day": "2027-01-03", "days": 1}, result["available"]["windows"])

    def test_overview_compare_and_window_mismatch(self):
        conn = self.read_conn()
        try:
            result = overview_mod.query_overview(conn, scope_id=SCOPE_ID, day="2027-01-03", compare_day="2027-01-02")
            self.assertEqual(result["window_mismatch"], False)
            self.assertEqual(result["compare_window"]["snapshot_id"], self.snap_prev)
            self.assertEqual(result["compare_totals"]["impressions"]["value"], 1000)
            self.assertEqual(result["delta"]["impressions"]["value"], 500)
            self.assertAlmostEqual(result["delta"]["impressions"]["pct"], 0.5)
            self.assertAlmostEqual(result["delta"]["acos"]["value"], 0.45 - 0.5)

            mismatched = overview_mod.query_overview(
                conn, scope_id=SCOPE_ID, day="2027-01-03", compare_day="2027-01-02", compare_window_days=7
            )
            self.assertTrue(mismatched["window_mismatch"])
            self.assertIsNone(mismatched["compare_window"])
            self.assertIsNone(mismatched["compare_totals"])
            codes = [w["code"] for w in mismatched["warnings"]]
            self.assertIn("window_mismatch", codes)
            self.assertIn("compare_window_unavailable", codes)
        finally:
            conn.close()

    def test_overview_window_unavailable_422(self):
        conn = self.read_conn()
        try:
            with self.assertRaises(ApiError) as ctx:
                overview_mod.query_overview(conn, scope_id=SCOPE_ID, day="2027-01-03", window_days=7)
        finally:
            conn.close()
        err = ctx.exception
        self.assertEqual(err.status, 422)
        self.assertEqual(err.code, "window_unavailable")
        self.assertEqual(err.extra["available_windows"], [
            {"start_day": "2027-01-02", "end_day": "2027-01-02", "days": 1},
            {"start_day": "2027-01-03", "end_day": "2027-01-03", "days": 1},
        ])

    def test_overview_default_day_and_missing_scope(self):
        conn = self.read_conn()
        try:
            result = overview_mod.query_overview(conn, scope_id=SCOPE_ID)
            self.assertEqual(result["day"], "2027-01-03")
            with self.assertRaises(ApiError) as ctx1:
                overview_mod.query_overview(conn, scope_id=None)
            self.assertEqual(ctx1.exception.status, 400)
            self.assertEqual(ctx1.exception.code, "SCOPE_REQUIRED")
            with self.assertRaises(ApiError) as ctx2:
                overview_mod.query_overview(conn, scope_id="S_NOPE")
            self.assertEqual(ctx2.exception.status, 404)
            with self.assertRaises(ApiError) as ctx3:
                overview_mod.query_overview(conn, scope_id=SCOPE_ID, day="2027/13/40")
            self.assertEqual(ctx3.exception.status, 400)
        finally:
            conn.close()

    def test_empty_scope_overview(self):
        self.add_scope("S_EMPTY", "EMPTY01")
        conn = self.read_conn()
        try:
            result = overview_mod.query_overview(conn, scope_id="S_EMPTY")
            scopes = overview_mod.list_scopes(conn)["scopes"]
        finally:
            conn.close()
        self.assertIsNone(result["day"])
        self.assertEqual(result["available"]["days"], [])
        self.assertEqual(result["totals"]["clicks"], {"value": None, "na_reason": "no_data"})
        empty = [s for s in scopes if s["scope_id"] == "S_EMPTY"][0]
        self.assertIsNone(empty["latest_ad_day"])
        self.assertEqual(empty["ad_windows"], [])

    def test_keywords_360_aggregates_and_inservice_T06_T08(self):
        conn = self.read_conn()
        try:
            result = keywords_mod.query_keywords(conn, scope_id=SCOPE_ID, day="2027-01-03")
            scopes = overview_mod.list_scopes(conn)["scopes"]
        finally:
            conn.close()
        meta = result["meta"]
        self.assertEqual(meta["entity"], "keyword")
        self.assertFalse(meta["rules_enabled"])
        self.assertEqual(meta["window"]["days"], 1)
        self.assertEqual(meta["window"]["snapshot_id"], self.snap_d)
        self.assertEqual(result["total"], 1)
        row = result["rows"][0]
        self.assertEqual(row["term"], "demo term")
        self.assertEqual(row["label"], "demo term")
        self.assertEqual(row["match_types"], ["精准", "广泛"])
        ads = row["ads"]
        self.assertEqual(ads["impressions"]["value"], 1500)
        self.assertEqual(ads["clicks"]["value"], 30)
        self.assertEqual(ads["orders"]["value"], 2)
        self.assertEqual(ads["spend_u"]["value"], 18_000_000)
        self.assertEqual(ads["sales_u"]["value"], 40_000_000)
        self.assertAlmostEqual(ads["ctr"]["value"], 0.02)
        self.assertAlmostEqual(ads["cvr"]["value"], 0.0666666667)
        self.assertEqual(ads["cpc_u"]["value"], 600000.0)
        self.assertAlmostEqual(ads["acos"]["value"], 0.45)
        self.assertAlmostEqual(ads["roas"]["value"], 2.2222222222)
        # 无 SIF：自然位为空且有原因
        self.assertEqual(row["rank"]["position"], None)
        self.assertEqual(row["rank"]["status"], "no_daily_sif")
        self.assertEqual(row["rank"]["no_data_reason"], "no_daily_sif")
        self.assertEqual(row["rank"]["change_status"], "missing_cur")
        self.assertEqual(row["rank"]["variant_count"], 0)
        # 在投：两个活动均启用 → active + 多活动
        inservice = row["inservice"]
        self.assertTrue(inservice["active"])
        self.assertEqual(inservice["reason"], "active")
        self.assertEqual(inservice["campaign_ids"], ["C1", "C2"])
        self.assertEqual(inservice["campaign_count"], 2)
        self.assertTrue(inservice["multi_campaign"])
        self.assertEqual(inservice["hover_note"], "在多个广告活动中")
        self.assertFalse(row["tracked"]["is_tracked"])
        self.assertEqual(row["rule_hits"], [])
        self.assertFalse(row["rules_enabled"])
        scope_entry = [s for s in scopes if s["scope_id"] == SCOPE_ID][0]
        self.assertEqual(scope_entry["latest_ad_day"], "2027-01-03")
        self.assertEqual(scope_entry["ad_windows"], [
            {"start_day": "2027-01-02", "end_day": "2027-01-02", "days": 1},
            {"start_day": "2027-01-03", "end_day": "2027-01-03", "days": 1},
        ])

    def test_keywords_entity_auto_and_targeting_separate(self):
        snaps = self.query("SELECT id FROM snapshot WHERE start_day='2027-01-03' AND series='ads'")
        snap = snaps[0]["id"]
        self.add_ad_row(snap, entity="商品定向", raw_term="close-match", target_name="自动定向", campaign_id="C1",
                        target_kind="close-match", match_type="close-match", impressions=200, clicks=2, spend=1, sales=0, orders=0)
        self.add_ad_row(snap, entity="商品定向", raw_term='asin="B0DEMO0099"', target_name="ASIN 定向", campaign_id="C1",
                        target_kind="ASIN", impressions=50, clicks=1, spend=0.5, sales=0, orders=0)
        conn = self.read_conn()
        try:
            auto = keywords_mod.query_keywords(conn, scope_id=SCOPE_ID, day="2027-01-03", entity="auto")
            targeting = keywords_mod.query_keywords(conn, scope_id=SCOPE_ID, day="2027-01-03", entity="targeting")
            kw = keywords_mod.query_keywords(conn, scope_id=SCOPE_ID, day="2027-01-03", entity="keyword")
        finally:
            conn.close()
        self.assertEqual([r["term"] for r in auto["rows"]], ["close-match"])
        auto_row = auto["rows"][0]
        self.assertEqual(auto_row["target_kind"], "close-match")
        self.assertEqual(auto_row["ads"]["impressions"]["value"], 200)
        self.assertIsNone(auto_row["rank"])
        self.assertIsNone(auto_row["tracked"])
        self.assertIsNone(auto_row["inservice"])
        self.assertEqual([r["term"] for r in targeting["rows"]], ['asin="B0DEMO0099"'])
        targeting_row = targeting["rows"][0]
        self.assertEqual(targeting_row["target_kind"], "ASIN")
        self.assertEqual(targeting_row["ads"]["impressions"]["value"], 50)
        self.assertIsNone(targeting_row["rank"])
        # 关键词列表不混入自动/商品定向
        self.assertEqual([r["term"] for r in kw["rows"]], ["demo term"])
        self.assertEqual(kw["rows"][0]["ads"]["impressions"]["value"], 1500)


class TestT07Ranks(QueryTestCase):
    def setUp(self):
        super().setUp()
        # 广告单日 2027-01-03：demo term 启用 C1
        self.snap_ads = self.add_snapshot("ads", "2027-01-03", "2027-01-03")
        self.add_campaign_row(self.snap_ads, "C1", "C1", (1000, 20, 10, 40, 2))
        self.add_ad_row(self.snap_ads, term="demo term", raw_term="demo term", campaign_id="C1", match_type="精准",
                        impressions=1000, clicks=20, spend=10, sales=40, orders=2, bid=1.0)
        # SIF 日快照：12-28=43, 12-29=37, 12-30=32, 12-31 无文件, 01-01 未收录, 01-02=24, 01-03=18
        self.sif_snaps = {}
        demo = {"2026-12-28": 43, "2026-12-29": 37, "2026-12-30": 32, "2027-01-01": None, "2027-01-02": 24, "2027-01-03": 18}
        var_a = {"2026-12-28": 8, "2026-12-29": 7, "2026-12-30": 6, "2027-01-01": None, "2027-01-02": 5, "2027-01-03": 4}
        var_b = {"2026-12-28": 15, "2026-12-29": 14, "2026-12-30": 13, "2027-01-01": 13, "2027-01-02": 12, "2027-01-03": 11}
        flat = {"2027-01-02": 10, "2027-01-03": 10}
        new = {"2027-01-01": None, "2027-01-02": None, "2027-01-03": 9}
        lost = {"2027-01-02": 5, "2027-01-03": None}
        for day in ("2026-12-28", "2026-12-29", "2026-12-30", "2027-01-01", "2027-01-02", "2027-01-03"):
            snap = self.add_snapshot("sif", day, day)
            self.sif_snaps[day] = snap
            if day in demo:
                if demo[day] is None:
                    self.add_rank(snap, "demo term", None, status="not_indexed", variant="B0DEMO001", detail="来源明示未收录")
                else:
                    self.add_rank(snap, "demo term", demo[day], variant="B0DEMO001", aba_rank=43000)
            if day in var_a:
                for term, variant, positions in (("variant term", "B0VAR00001", var_a), ("variant term", "B0VAR00002", var_b)):
                    pos = positions[day]
                    if pos is None:
                        self.add_rank(snap, term, None, status="not_indexed", variant=variant)
                    else:
                        self.add_rank(snap, term, pos, variant=variant)
            if day in flat:
                self.add_rank(snap, "flat term", flat[day], variant="B0FLAT0001")
            if day in new:
                if new[day] is None:
                    self.add_rank(snap, "new term", None, status="not_indexed", variant="B0NEW0001")
                else:
                    self.add_rank(snap, "new term", new[day], variant="B0NEW0001")
            if day in lost:
                if lost[day] is None:
                    self.add_rank(snap, "lost term", None, status="not_indexed", variant="B0LOST001")
                else:
                    self.add_rank(snap, "lost term", lost[day], variant="B0LOST001")

    def test_ranks_two_period_and_seven_day_T07(self):
        conn = self.read_conn()
        try:
            result = ranks_mod.query_ranks(conn, scope_id=SCOPE_ID, day="2027-01-03")
        finally:
            conn.close()
        self.assertEqual(result["day"], "2027-01-03")
        self.assertEqual(result["compare_day"], "2027-01-02")
        self.assertEqual(result["view"], "product")
        self.assertEqual(result["coverage"]["missing_days"], ["2026-12-31"])
        self.assertEqual(result["coverage"]["seven_day_window"],
                         {"start_day": "2026-12-28", "end_day": "2027-01-03", "days": 7})
        self.assertTrue(result["coverage"]["sif_day_available"])
        self.assertTrue(result["coverage"]["compare_day_available"])
        rows = {r["term"]: r for r in result["rows"]}
        demo = rows["demo term"]
        self.assertEqual(demo["position"], 18)
        self.assertEqual(demo["position_status"], "ranked")
        self.assertEqual(demo["compare_position"], 24)
        self.assertEqual(demo["compare_status"], "ranked")
        self.assertEqual(demo["change"], 6)
        self.assertEqual(demo["change_status"], "up")
        self.assertEqual(demo["variant_count"], 1)
        self.assertEqual(demo["variants"][0]["variant"], "B0DEMO001")
        seven = demo["seven_day"]
        self.assertEqual(seven["best"], 18)
        self.assertEqual(seven["worst"], 43)
        self.assertAlmostEqual(seven["avg"], 30.8)
        self.assertEqual(seven["change"], 25)
        self.assertEqual(seven["ranked_days"], 5)
        self.assertEqual(seven["collected_days"], 6)
        self.assertEqual(seven["missing_days"], 1)
        self.assertEqual(seven["window_days"], 7)
        self.assertEqual(seven["start_day"], "2026-12-28")
        self.assertEqual(seven["end_day"], "2027-01-03")
        # 价值分层：名次 18→系数 2（16-48），ABA 43000→系数 3（≤200000），合计 5 → 高
        self.assertEqual(demo["value"], {"score": 5, "tier": "高", "rank_coef": 2, "aba_coef": 3, "na_reason": None})
        self.assertEqual(demo["value_tier"], "高")
        self.assertTrue(demo["inservice"]["active"])
        self.assertEqual(demo["inservice"]["campaign_ids"], ["C1"])
        self.assertFalse(demo["inservice"]["multi_campaign"])
        self.assertEqual(demo["rule_hits"], [])
        self.assertFalse(demo["rules_enabled"])
        # 产品级：variant term 取 4/11 最优 = 4，对比期 5/12 最优 = 5
        variant = rows["variant term"]
        self.assertEqual(variant["position"], 4)
        self.assertEqual(variant["compare_position"], 5)
        self.assertEqual(variant["change"], 1)
        self.assertEqual(variant["change_status"], "up")
        self.assertEqual(variant["variant_count"], 2)
        self.assertEqual(variant["seven_day"]["best"], 4)
        # 其它状态枚举
        self.assertEqual(rows["flat term"]["change_status"], "flat")
        self.assertEqual(rows["flat term"]["change"], 0)
        self.assertEqual(rows["new term"]["change_status"], "new_indexed")
        self.assertEqual(rows["new term"]["change"], None)
        self.assertEqual(rows["lost term"]["change_status"], "not_indexed")
        self.assertEqual(rows["lost term"]["position_status"], "not_indexed")
        self.assertEqual(rows["lost term"]["position"], None)
        counts = result["counts"]
        self.assertEqual(counts["up"], 2)
        self.assertEqual(counts["flat"], 1)
        self.assertEqual(counts["new_indexed"], 1)
        self.assertEqual(counts["not_indexed"], 1)
        self.assertEqual(sum(counts.values()), result["total"])
        self.assertEqual(result["total"], 5)

    def test_ranks_arbitrary_period_and_variant_view(self):
        conn = self.read_conn()
        try:
            result = ranks_mod.query_ranks(
                conn, scope_id=SCOPE_ID, day="2027-01-03", compare_day="2026-12-30",
                view="variant", variant="B0VAR00001",
            )
            no_variant = None
            try:
                ranks_mod.query_ranks(conn, scope_id=SCOPE_ID, day="2027-01-03", view="variant")
            except ApiError as exc:
                no_variant = exc
        finally:
            conn.close()
        rows = {r["term"]: r for r in result["rows"]}
        variant = rows["variant term"]
        self.assertEqual(variant["variant"], "B0VAR00001")
        self.assertEqual(variant["position"], 4)
        self.assertEqual(variant["compare_position"], 6)
        self.assertEqual(variant["change"], 2)
        self.assertEqual(variant["change_status"], "up")
        self.assertAlmostEqual(variant["seven_day"]["avg"], 6.0)
        self.assertEqual(variant["seven_day"]["change"], 4)
        # demo term 没有该子体行 → no_data
        self.assertEqual(rows["demo term"]["position_status"], "no_data")
        self.assertIsNone(rows["demo term"]["position"])
        self.assertEqual(no_variant.code, "VARIANT_REQUIRED")
        self.assertEqual(no_variant.status, 400)

    def test_ranks_filters_sort_pagination(self):
        conn = self.read_conn()
        try:
            result = ranks_mod.query_ranks(
                conn, scope_id=SCOPE_ID, day="2027-01-03", rank_change="up", sort="position", order="asc",
                page=1, page_size=1,
            )
            bad_sort = None
            try:
                ranks_mod.query_ranks(conn, scope_id=SCOPE_ID, day="2027-01-03", sort="nope")
            except ApiError as exc:
                bad_sort = exc
            bad_change = None
            try:
                ranks_mod.query_ranks(conn, scope_id=SCOPE_ID, day="2027-01-03", rank_change="nope")
            except ApiError as exc:
                bad_change = exc
        finally:
            conn.close()
        self.assertEqual(result["total"], 2)
        self.assertEqual(len(result["rows"]), 1)
        self.assertEqual(result["rows"][0]["term"], "variant term")
        self.assertEqual((result["page"], result["page_size"], result["sort"], result["order"]), (1, 1, "position", "asc"))
        self.assertEqual(bad_sort.code, "INVALID_SORT")
        self.assertEqual(bad_change.code, "BAD_REQUEST")

    def test_rank_value_tiers_boundaries_and_config(self):
        conn = self.read_conn()
        try:
            settings = all_settings(conn)
        finally:
            conn.close()
        # 自然排名边界 ≤5=4, 6-15=3, 16-48=2, >48=1
        self.assertEqual(ranks_mod.compute_value(5, 10000, settings)["score"], 8)
        self.assertEqual(ranks_mod.compute_value(5, 10000, settings)["tier"], "高")
        self.assertEqual(ranks_mod.compute_value(6, 10001, settings)["rank_coef"], 3)
        self.assertEqual(ranks_mod.compute_value(15, 200000, settings)["rank_coef"], 3)
        self.assertEqual(ranks_mod.compute_value(16, 200001, settings)["rank_coef"], 2)
        self.assertEqual(ranks_mod.compute_value(48, 500000, settings)["rank_coef"], 2)
        self.assertEqual(ranks_mod.compute_value(49, 500001, settings)["rank_coef"], 1)
        self.assertEqual(ranks_mod.compute_value(6, 10001, settings)["aba_coef"], 3)
        self.assertEqual(ranks_mod.compute_value(6, 200000, settings)["aba_coef"], 3)
        self.assertEqual(ranks_mod.compute_value(6, 200001, settings)["aba_coef"], 2)
        self.assertEqual(ranks_mod.compute_value(6, 500000, settings)["aba_coef"], 2)
        self.assertEqual(ranks_mod.compute_value(6, 500001, settings)["aba_coef"], 1)
        # 合计边界：5 高、3-4 中、≤2 低
        self.assertEqual(ranks_mod.compute_value(5, 10000, settings)["tier"], "高")  # 4+4=8
        self.assertEqual(ranks_mod.compute_value(15, 20000, settings)["tier"], "高")  # 3+3=6
        self.assertEqual(ranks_mod.compute_value(16, 200001, settings)["tier"], "中")  # 2+2=4
        self.assertEqual(ranks_mod.compute_value(16, 500001, settings)["tier"], "中")  # 2+1=3
        self.assertEqual(ranks_mod.compute_value(49, 500001, settings)["tier"], "低")  # 1+1=2
        # 缺失系数 → 空 + 原因
        missing = ranks_mod.compute_value(None, 43000, settings)
        self.assertIsNone(missing["score"])
        self.assertIsNone(missing["tier"])
        self.assertEqual(missing["na_reason"], "missing_field")
        both_missing = ranks_mod.compute_value(None, None, settings)
        self.assertEqual(both_missing["na_reason"], "no_data")
        # 可配置：修改分段后边界随之变化
        custom = dict(settings)
        custom["value_tier.rank_bands"] = [
            {"max_position": 10, "coef": 4},
            {"max_position": None, "coef": 1},
        ]
        self.assertEqual(ranks_mod.compute_value(18, 43000, custom)["rank_coef"], 1)

    def test_ranks_aba_default_filter_and_disable(self):
        snap = self.sif_snaps["2027-01-03"]
        self.add_rank(snap, D_NOISE, 30, variant="B0NOISE01", aba_rank=2_000_000)
        conn = self.read_conn()
        try:
            default = ranks_mod.query_ranks(conn, scope_id=SCOPE_ID, day="2027-01-03")
            disabled = ranks_mod.query_ranks(conn, scope_id=SCOPE_ID, day="2027-01-03", aba_max="")
            limited = ranks_mod.query_ranks(conn, scope_id=SCOPE_ID, day="2027-01-03", aba_max=100000)
        finally:
            conn.close()
        self.assertNotIn(D_NOISE, [r["term"] for r in default["rows"]])
        self.assertIn(D_NOISE, [r["term"] for r in disabled["rows"]])
        terms_limited = [r["term"] for r in limited["rows"]]
        # 43000 <= 100000，应保留 demo term；仅 >100000 的被过滤
        self.assertIn("demo term", terms_limited)
        self.assertNotIn(D_NOISE, terms_limited)
        noise_row = [r for r in disabled["rows"] if r["term"] == D_NOISE][0]
        self.assertEqual(noise_row["value"]["aba_coef"], 1)

    def test_keywords_detail_axes_breakdown_T07(self):
        conn = self.read_conn()
        try:
            detail = keywords_mod.query_keyword_detail(conn, scope_id=SCOPE_ID, term="demo term", day="2027-01-03")
            variant_detail = keywords_mod.query_keyword_detail(
                conn, scope_id=SCOPE_ID, term="variant term", day="2027-01-03", view="variant", variant="B0VAR00001"
            )
            missing = None
            try:
                keywords_mod.query_keyword_detail(conn, scope_id=SCOPE_ID, term="no such term xyz", day="2027-01-03")
            except ApiError as exc:
                missing = exc
        finally:
            conn.close()
        self.assertEqual(detail["term"], "demo term")
        self.assertEqual(detail["day"], "2027-01-03")
        self.assertEqual(detail["compare_day"], "2027-01-02")
        ads = detail["ads"]
        self.assertEqual(ads["window"]["days"], 1)
        self.assertEqual(ads["window"]["snapshot_id"], self.snap_ads)
        self.assertEqual(len(ads["by_day"]), 7)
        self.assertEqual([d["day"] for d in ads["by_day"]][0], "2026-12-28")
        self.assertEqual([d["day"] for d in ads["by_day"]][-1], "2027-01-03")
        last = ads["by_day"][-1]
        self.assertTrue(last["is_single_day"])
        self.assertTrue(last["has_snapshot"])
        self.assertEqual(last["metrics"]["clicks"]["value"], 20)
        self.assertEqual(ads["by_day"][0]["metrics"]["clicks"], {"value": None, "na_reason": "no_data"})
        self.assertEqual(len(ads["breakdown"]), 1)
        b = ads["breakdown"][0]
        self.assertEqual((b["campaign_id"], b["match_type"], b["state"]), ("C1", "精准", "已启用"))
        self.assertEqual(b["metrics"]["spend_u"]["value"], 10_000_000)
        self.assertEqual(b["metrics"]["acos"]["value"], 0.25)
        ranks = detail["ranks"]
        self.assertEqual(ranks["view"], "product")
        by_day = {d["day"]: d for d in ranks["by_day"]}
        self.assertEqual(by_day["2026-12-28"]["position"], 43)
        self.assertTrue(by_day["2026-12-28"]["has_data"])
        self.assertEqual(by_day["2026-12-31"]["status"], "no_daily_sif")
        self.assertFalse(by_day["2026-12-31"]["has_data"])
        self.assertEqual(by_day["2027-01-01"]["status"], "not_indexed")
        self.assertIsNone(by_day["2027-01-01"]["position"])
        self.assertTrue(by_day["2027-01-01"]["has_data"])
        self.assertEqual(by_day["2027-01-03"]["position"], 18)
        self.assertEqual(ranks["seven_day"]["avg"], 30.8)
        self.assertEqual(ranks["variants"][0]["variant"], "B0DEMO001")
        ins = detail["inservice"]
        self.assertTrue(ins["active"])
        self.assertEqual(ins["reason"], "active")
        self.assertEqual(ins["campaign_ids"], ["C1"])
        self.assertEqual(len(ins["history"]), 7)
        history = {h["day"]: h for h in ins["history"]}
        self.assertTrue(history["2027-01-03"]["active"])
        self.assertEqual(history["2026-12-31"]["reason"], "no_daily_report")
        self.assertFalse(history["2026-12-31"]["active"])
        self.assertFalse(detail["rules_enabled"])
        self.assertEqual(detail["rule_hits"], [])
        # 子体视图
        self.assertEqual(variant_detail["ranks"]["view"], "variant")
        self.assertEqual(variant_detail["ranks"]["variant"], "B0VAR00001")
        v_by_day = {d["day"]: d for d in variant_detail["ranks"]["by_day"]}
        self.assertEqual(v_by_day["2027-01-03"]["position"], 4)
        self.assertEqual(variant_detail["ranks"]["seven_day"]["best"], 4)
        self.assertEqual(missing.status, 404)


class TestT08InserviceAndTracked(QueryTestCase):
    def setUp(self):
        super().setUp()
        self.snap_d = self.add_snapshot("ads", "2027-01-03", "2027-01-03")
        self.add_campaign_row(self.snap_d, "C1", "C1", (1000, 20, 10, 40, 2))
        # 已启用，单活动
        self.add_ad_row(self.snap_d, term="demo term", raw_term="demo term", campaign_id="C1", match_type="精准",
                        impressions=1000, clicks=20, spend=10, sales=40, orders=2, bid=1.0)
        # 多活动：同词两个活动均启用
        self.add_ad_row(self.snap_d, term="multi term", raw_term="multi term", campaign_id="C1", match_type="精准",
                        impressions=100, clicks=1, spend=1, sales=0, orders=0)
        self.add_ad_row(self.snap_d, term="multi term", raw_term="MULTI TERM", campaign_id="C2", match_type="广泛",
                        impressions=50, clicks=1, spend=0.5, sales=0, orders=0)
        # 全部暂停
        self.add_ad_row(self.snap_d, term="paused term", raw_term="paused term", campaign_id="C1", match_type="精准",
                        state="已暂停", impressions=10, clicks=0, spend=0, sales=0, orders=0)
        # 状态未知
        self.add_ad_row(self.snap_d, term="unknown term", raw_term="unknown term", campaign_id="C1", match_type="精准",
                        state="", impressions=10, clicks=0, spend=0, sales=0, orders=0)
        # 混合：一行启用 + 一行暂停 → 在投
        self.add_ad_row(self.snap_d, term="mixed term", raw_term="mixed term", campaign_id="C1", match_type="精准",
                        state="已启用", impressions=10, clicks=0, spend=0, sales=0, orders=0)
        self.add_ad_row(self.snap_d, term="mixed term", raw_term="mixed term", campaign_id="C2", match_type="广泛",
                        state="已暂停", impressions=10, clicks=0, spend=0, sales=0, orders=0)
        # SIF 01-03：demo term 18；sif only term 46（无广告）
        self.sif_d = self.add_snapshot("sif", "2027-01-03", "2027-01-03")
        self.add_rank(self.sif_d, "demo term", 18, variant="B0DEMO001")
        self.add_rank(self.sif_d, "sif only term", 46, variant="B0ONLY0001")
        # 多日窗口覆盖 2026-12-31（当天无单日报表、无 SIF）
        self.add_ad_row(self.add_snapshot("ads", "2026-12-28", "2027-01-03", days=7), term="demo term",
                        raw_term="demo term", campaign_id="C7", match_type="广泛",
                        impressions=7000, clicks=70, spend=70, sales=140, orders=7)

    def test_inservice_reasons_and_multi_campaign_T08(self):
        conn = self.read_conn()
        try:
            ctx_d = inservice_mod.load_day_context(conn, SCOPE_ID, "2027-01-03")
            active = ctx_d.for_term("demo term")
            multi = ctx_d.for_term("multi term")
            paused = ctx_d.for_term("paused term")
            unknown = ctx_d.for_term("unknown term")
            mixed = ctx_d.for_term("mixed term")
            not_appeared = ctx_d.for_term("sif only term")
            no_report_ctx = inservice_mod.load_day_context(conn, SCOPE_ID, "2026-12-31")
            no_report = no_report_ctx.for_term("demo term")
            no_sif_kw = keywords_mod.query_keywords(conn, scope_id=SCOPE_ID, day="2027-01-03")
        finally:
            conn.close()
        self.assertEqual((active["active"], active["reason"]), (True, "active"))
        self.assertEqual(active["campaign_ids"], ["C1"])
        self.assertEqual((multi["active"], multi["reason"]), (True, "active"))
        self.assertEqual(multi["campaign_ids"], ["C1", "C2"])
        self.assertEqual(multi["campaign_count"], 2)
        self.assertTrue(multi["multi_campaign"])
        self.assertEqual(multi["hover_note"], "在多个广告活动中")
        self.assertEqual((paused["active"], paused["reason"]), (False, "paused"))
        self.assertEqual((unknown["active"], unknown["reason"]), (False, "state_unknown"))
        self.assertEqual((mixed["active"], mixed["reason"]), (True, "active"))
        self.assertEqual((not_appeared["active"], not_appeared["reason"]), (False, "not_appeared"))
        # 仅有覆盖当日的多日窗口快照 → 不在投 + no_daily_report_window_only
        self.assertEqual((no_report["active"], no_report["reason"]), (False, "no_daily_report_window_only"))
        # 无任何快照日 → no_daily_report
        conn = self.read_conn()
        try:
            none_ctx = inservice_mod.load_day_context(conn, SCOPE_ID, "2027-01-10")
            none = none_ctx.for_term("demo term")
        finally:
            conn.close()
        self.assertEqual((none["active"], none["reason"]), (False, "no_daily_report"))
        rows = {r["term"]: r for r in no_sif_kw["rows"]}
        # sif only term 出现在关键词 360：广告 no_data，自然位有数据，在投 not_appeared
        sif_only = rows["sif only term"]
        self.assertEqual(sif_only["ads"]["clicks"], {"value": None, "na_reason": "no_data"})
        self.assertEqual(sif_only["ads"]["ctr"], {"value": None, "na_reason": "no_data"})
        self.assertEqual(sif_only["rank"]["position"], 46)
        self.assertEqual(sif_only["rank"]["status"], "ranked")
        self.assertEqual(sif_only["rank"]["change_status"], "missing_prev")
        self.assertFalse(sif_only["inservice"]["active"])
        self.assertEqual(sif_only["inservice"]["reason"], "not_appeared")
        self.assertEqual(sif_only["match_types"], [])
        # paused/unknown 关键词也出现在列表（来自广告）
        self.assertEqual(rows["paused term"]["inservice"]["reason"], "paused")
        self.assertEqual(rows["unknown term"]["inservice"]["reason"], "state_unknown")
        self.assertTrue(rows["multi term"]["inservice"]["multi_campaign"])
        # demo term 广告指标只来自关键词行（不混活动层）
        self.assertEqual(rows["demo term"]["ads"]["impressions"]["value"], 1000)
        # 广告关键词无 SIF 的只在一侧也保留；SIF 快照存在但词未出现 → no_data（不是 no_daily_sif）
        self.assertEqual(rows["paused term"]["rank"]["status"], "no_data")
        self.assertEqual(rows["paused term"]["rank"]["no_data_reason"], "not_in_sif")

    def test_tracked_upsert_list_disabled_and_objects(self):
        ctx = FakeCtx(self)
        created = tracked_mod.upsert_tracked(ctx, {
            "scope_id": SCOPE_ID, "term": "Demo  Term", "label": "DEMO TERM", "tag": "重点",
            "enabled": True, "note": "重点盯", "since_day": "2027-01-01", "until_day": None,
        })
        self.assertEqual(created["term"], "demo term")
        self.assertEqual(created["label"], "DEMO TERM")
        self.assertTrue(created["enabled"])
        self.assertEqual(created["note"], "重点盯")
        self.assertEqual(created["since_day"], "2027-01-01")
        # 再次 upsert 同键：更新而非重复
        updated = tracked_mod.upsert_tracked(ctx, {
            "scope_id": SCOPE_ID, "term": "demo term", "enabled": False, "note": "暂停追踪",
        })
        self.assertFalse(updated["enabled"])
        self.assertEqual(updated["label"], "DEMO TERM")  # 未给 label 保留原展示标签
        self.assertEqual(updated["note"], "暂停追踪")
        conn = self.read_conn()
        try:
            all_items = tracked_mod.list_tracked(conn, SCOPE_ID, include_disabled=True)
            only_enabled = tracked_mod.list_tracked(conn, SCOPE_ID, include_disabled=False)
            obj = tracked_mod.tracked_object_for_term(conn, SCOPE_ID, "demo term")
            untracked = tracked_mod.tracked_object_for_term(conn, SCOPE_ID, "other term")
        finally:
            conn.close()
        self.assertEqual(all_items["total"], 1)
        self.assertEqual(only_enabled["total"], 0)
        self.assertEqual(obj["is_tracked"], True)
        self.assertEqual(obj["tags"], ["重点"])
        self.assertEqual(obj["enabled"], False)
        self.assertEqual(obj["note"], "暂停追踪")
        self.assertFalse(untracked["is_tracked"])
        self.assertEqual(untracked["tags"], [])
        # 校验
        with self.assertRaises(ApiError) as e1:
            tracked_mod.upsert_tracked(ctx, {"scope_id": SCOPE_ID, "term": "  "})
        self.assertEqual(e1.exception.status, 400)
        with self.assertRaises(ApiError) as e2:
            tracked_mod.upsert_tracked(ctx, {"scope_id": "S_NOPE", "term": "demo term"})
        self.assertEqual(e2.exception.status, 404)
        with self.assertRaises(ApiError) as e3:
            tracked_mod.upsert_tracked(ctx, {"scope_id": SCOPE_ID, "term": "demo term", "since_day": "2027-13-40"})
        self.assertEqual(e3.exception.status, 400)
        with self.assertRaises(ApiError) as e4:
            tracked_mod.upsert_tracked(ctx, {"scope_id": SCOPE_ID, "term": "demo term", "enabled": "maybe"})
        self.assertEqual(e4.exception.status, 422)

    def test_tracked_import_export_and_overview_moves(self):
        ctx = FakeCtx(self)
        self.add_tracked("demo term", note="已有关键词")
        csv_content = (
            "关键词,备注,启停,生效开始,生效结束\n"
            "demo term,更新备注,是,2027-01-01,\n"
            "multi term,新增词,是,,2027-12-31\n"
            "\n"
            ",空关键词,是,,\n"
            "bad enabled term,x,或者,,,\n"
        ).encode("utf-8")
        summary = tracked_mod.import_tracked(ctx, scope_id=SCOPE_ID, filename="tracked.csv", data=csv_content)
        self.assertEqual(summary["updated"], 1)
        self.assertEqual(summary["added"], 1)
        self.assertEqual(summary["skipped"], 1)
        self.assertEqual(summary["total"], 5)
        error_fields = [e["field"] for e in summary["errors"]]
        self.assertIn("关键词", error_fields)
        self.assertIn("启停", error_fields)
        self.assertTrue(all("row" in e and e["message"] for e in summary["errors"]))
        conn = self.read_conn()
        try:
            items = tracked_mod.list_tracked(conn, SCOPE_ID)["items"]
        finally:
            conn.close()
        by_term = {i["term"]: i for i in items}
        self.assertEqual(by_term["demo term"]["note"], "更新备注")
        self.assertEqual(by_term["multi term"]["until_day"], "2027-12-31")
        # 导出 csv/xlsx
        filename, content_type, content = tracked_mod.export_tracked(ctx, scope_id=SCOPE_ID, fmt="csv")
        text = content.decode("utf-8-sig")
        self.assertEqual(filename, "tracked_DEMO01.csv")
        self.assertIn("text/csv", content_type)
        self.assertIn("关键词,展示标签", text)
        self.assertIn("demo term", text)
        filename_x, content_type_x, content_x = tracked_mod.export_tracked(ctx, scope_id=SCOPE_ID, fmt="xlsx")
        self.assertTrue(filename_x.endswith(".xlsx"))
        self.assertIn("spreadsheetml", content_type_x)
        self.assertTrue(content_x.startswith(b"PK"))
        # 重点词自然位变动：tracked demo term（multi term 无 SIF 行 → missing_cur）
        self.add_tracked("multi term")  # 已存在；覆盖 enabled true
        conn = self.read_conn()
        try:
            result = overview_mod.query_overview(conn, scope_id=SCOPE_ID, day="2027-01-03", compare_day="2027-01-02")
        finally:
            conn.close()
        moves = result["tracked_rank_moves"]
        # demo term: 无对比日 SIF 快照（01-02 不存在）→ missing_prev
        self.assertEqual(moves["total"], 2)
        self.assertEqual(moves["missing_prev"], 1)
        self.assertEqual(moves["missing_cur"], 1)
        self.assertEqual(moves["day"], "2027-01-03")


class TestSifOnlyOverview(QueryTestCase):
    """D-01a：仅 SIF / 无广告范围 overview 应 200 + 广告空态原因（契约 03 §4）。"""

    def setUp(self):
        super().setUp()
        self.add_scope("S_SIFONLY", "DEMO09")
        self.add_tracked("demo term", note="仅SIF", scope_id="S_SIFONLY")
        self.sif_prev = self.add_snapshot("sif", "2027-01-02", "2027-01-02", scope_id="S_SIFONLY")
        self.sif_cur = self.add_snapshot("sif", "2027-01-03", "2027-01-03", scope_id="S_SIFONLY")
        self.add_rank(self.sif_prev, "demo term", 24, variant="B0DEMO001")
        self.add_rank(self.sif_cur, "demo term", 18, variant="B0DEMO001")

    def test_sif_only_overview_returns_200_with_ads_empty_reason(self):
        conn = self.read_conn()
        try:
            result = overview_mod.query_overview(conn, scope_id="S_SIFONLY", day="2027-01-03")
        finally:
            conn.close()
        self.assertEqual(result["day"], "2027-01-03")
        self.assertIsNone(result["window"])
        self.assertEqual(result["layer"], "none")
        self.assertFalse(result["ads"]["available"])
        self.assertEqual(result["ads"]["reason"], "no_data")
        self.assertIsNone(result["ads"]["window"])
        # 广告合计为空并带原因，不伪造 0
        for key in metrics_mod.METRIC_KEYS:
            self.assertEqual(result["totals"][key], {"value": None, "na_reason": "no_data"}, key)
        self.assertIsNone(result["compare_totals"])
        self.assertIsNone(result["delta"])
        self.assertIn("NO_ADS_DATA", [w["code"] for w in result["warnings"]])
        self.assertTrue(all(w["message"] and w["hint"] for w in result["warnings"]))
        # 重点词自然位变动仍基于 SIF 计算
        moves = result["tracked_rank_moves"]
        self.assertEqual(moves["total"], 1)
        self.assertEqual(moves["improved"], 1)
        self.assertEqual(moves["day"], "2027-01-03")
        self.assertEqual(moves["compare_day"], "2027-01-02")
        self.assertTrue(moves["compare_day_available"])
        # 覆盖 / 可用日期 / 趋势仍可用
        self.assertEqual(result["coverage"]["ad_days_available"], 0)
        self.assertEqual(result["coverage"]["sif_days_available"], 2)
        self.assertEqual(len(result["coverage"]["missing_days"]), 5)
        self.assertEqual(result["available"]["days"], ["2027-01-02", "2027-01-03"])
        self.assertEqual(result["available"]["windows"], [])
        self.assertEqual(len(result["trend"]["x"]), 7)
        self.assertTrue(all(v is None for v in result["trend"]["ad_metrics"]["clicks"]["values"]))
        self.assertEqual(result["trend"]["tracked_moves"]["improved"]["values"][-1], 1)

    def test_no_data_at_all_is_empty_state_and_ads_but_missing_window_keeps_422(self):
        self.add_scope("S_EMPTY2", "DEMO02")
        # 有广告快照但请求日期/窗口不存在 → 仍 422
        self.add_scope("S_ADS_OTHER_DAY", "DEMO03")
        self.add_snapshot("ads", "2027-01-01", "2027-01-01", scope_id="S_ADS_OTHER_DAY")
        self.add_snapshot("sif", "2027-01-03", "2027-01-03", scope_id="S_ADS_OTHER_DAY")
        conn = self.read_conn()
        try:
            no_data = overview_mod.query_overview(conn, scope_id="S_EMPTY2", day="2027-01-03")
            no_data_default = overview_mod.query_overview(conn, scope_id="S_EMPTY2")
            with self.assertRaises(ApiError) as ctx:
                overview_mod.query_overview(conn, scope_id="S_ADS_OTHER_DAY", day="2027-01-03")
        finally:
            conn.close()
        self.assertEqual(no_data["day"], "2027-01-03")
        self.assertEqual(no_data["totals"]["clicks"], {"value": None, "na_reason": "no_data"})
        self.assertFalse(no_data["ads"]["available"])
        self.assertIn("NO_ADS_DATA", [w["code"] for w in no_data["warnings"]])
        self.assertEqual(no_data["available"]["days"], [])
        self.assertEqual(no_data["tracked_rank_moves"]["total"], 0)
        # 完全无数据（缺省 day）仍走空态
        self.assertIsNone(no_data_default["day"])
        self.assertEqual(no_data_default["available"]["days"], [])
        self.assertEqual(no_data_default["totals"]["clicks"], {"value": None, "na_reason": "no_data"})
        # 有广告但指定窗口不存在 → 422 + available_windows
        self.assertEqual(ctx.exception.status, 422)
        self.assertEqual(ctx.exception.code, "window_unavailable")
        self.assertEqual(ctx.exception.extra["available_windows"],
                         [{"start_day": "2027-01-01", "end_day": "2027-01-01", "days": 1}])
        self.assertEqual(len(ctx.exception.extra["available_days"]), 2)


class TestRuleHits(QueryTestCase):
    """FR-37：规则发布启用后关键词 360 / 详情 / 自然位展示命中；无规则或禁用时为空。"""

    def setUp(self):
        super().setUp()
        self.snap = self.add_snapshot("ads", "2027-01-03", "2027-01-03")
        # demo term：点击 20、订单 0 → 命中 R1（点击≥10 降价）与 R2（点击≥10 且订单=0 暂停）
        self.add_ad_row(self.snap, term="demo term", raw_term="demo term", campaign_id="C1", match_type="精准",
                        impressions=1000, clicks=20, spend=10, sales=0, orders=0, bid=1.0)
        # 已暂停：命中条件满足但受保护 → 不产生命中
        self.add_ad_row(self.snap, term="paused term", raw_term="paused term", campaign_id="C1", match_type="精准",
                        state="已暂停", impressions=1000, clicks=20, spend=10, sales=0, orders=0, bid=1.0)
        # 不满足点击≥10 → 不命中
        self.add_ad_row(self.snap, term="low click term", raw_term="low click term", campaign_id="C1", match_type="精准",
                        impressions=100, clicks=2, spend=1, sales=0, orders=0, bid=0.5)
        # 有单：点击 5 不满足点击≥10，但用于产品专属规则（订单>0 提价）
        self.add_ad_row(self.snap, term="order term", raw_term="order term", campaign_id="C1", match_type="精准",
                        impressions=500, clicks=5, spend=5, sales=40, orders=2, bid=0.8)
        # 商品定向：自动 close-match 与 ASIN 定向各一行，点击 20 → 命中
        self.add_ad_row(self.snap, entity="商品定向", raw_term="close-match", target_name="自动定向",
                        campaign_id="C1", target_kind="close-match", match_type="close-match",
                        impressions=200, clicks=20, spend=2, sales=0, orders=0, bid=0.35)
        self.add_ad_row(self.snap, entity="商品定向", raw_term='asin="B0DEMO0099"', target_name="ASIN 定向",
                        campaign_id="C1", target_kind="ASIN",
                        impressions=100, clicks=20, spend=2, sales=0, orders=0, bid=0.45)
        # SIF：demo term 18、variant term 4（自然位观察规则 ≤20 命中）
        self.sif = self.add_snapshot("sif", "2027-01-03", "2027-01-03")
        self.add_rank(self.sif, "demo term", 18, variant="B0DEMO001")
        self.add_rank(self.sif, "variant term", 4, variant="B0VAR00001")

    def _publish(self, owner="common", rules=None, enabled=True):
        from aoas_ads.rules import service as rules_service

        ctx = FakeCtx(self)
        conn = ctx.open_db()
        try:
            rs = rules_service.create_ruleset(
                ctx, conn, {"owner": owner, "name": f"{owner} 规则", "enabled": enabled, "rules": rules or []}
            )
            return rules_service.publish_ruleset(ctx, conn, rs["id"], {})
        finally:
            conn.close()

    def _rules(self):
        return [
            {
                "id": "R1", "name": "点击量≥10 → 降低竞价 10%",
                "entities": ["关键词", "商品定向"], "action": "降低竞价", "adj_percent": 10,
                "conditions": [{"field": "点击量", "op": ">=", "value": 10}],
            },
            {
                "id": "R2", "name": "点击量≥10 且订单=0 → 暂停",
                "entities": ["关键词", "商品定向"], "action": "暂停",
                "conditions": [
                    {"field": "点击量", "op": ">=", "value": 10},
                    {"field": "订单数量", "op": "=", "value": 0, "logic": "且"},
                ],
            },
            {
                "id": "O1", "name": "自然位≤20 观察",
                "entities": ["关键词", "商品定向"], "action": "观察", "scope": "natural",
                "rank_condition": {"op": "<=", "position": 20},
            },
        ]

    def _queries(self):
        conn = self.read_conn()
        try:
            kw = keywords_mod.query_keywords(conn, scope_id=SCOPE_ID, day="2027-01-03")
            ranks = ranks_mod.query_ranks(conn, scope_id=SCOPE_ID, day="2027-01-03")
            detail = keywords_mod.query_keyword_detail(conn, scope_id=SCOPE_ID, term="demo term", day="2027-01-03")
            paused_detail = keywords_mod.query_keyword_detail(conn, scope_id=SCOPE_ID, term="paused term", day="2027-01-03")
        finally:
            conn.close()
        return kw, ranks, detail, paused_detail

    def test_no_ruleset_or_disabled_keeps_first_phase_empty(self):
        # 无规则集
        kw, ranks, detail, paused_detail = self._queries()
        self.assertFalse(kw["meta"]["rules_enabled"])
        self.assertIsNone(kw["meta"]["ruleset"])
        self.assertTrue(all(r["rules_enabled"] is False and r["rule_hits"] == [] for r in kw["rows"]))
        self.assertFalse(ranks["rules_enabled"])
        self.assertTrue(all(r["rule_hits"] == [] for r in ranks["rows"]))
        self.assertFalse(detail["rules_enabled"])
        self.assertEqual(detail["rule_hits"], [])
        # 草稿（未发布、未启用）不影响
        self._publish(enabled=False)
        kw, ranks, detail, paused_detail = self._queries()
        self.assertFalse(kw["meta"]["rules_enabled"])
        self.assertTrue(all(r["rule_hits"] == [] for r in kw["rows"]))
        self.assertFalse(ranks["rules_enabled"])
        self.assertEqual(detail["rule_hits"], [])
        # 发布但 enabled=false（rules.enabled=false）
        self._publish(enabled=False)
        kw, ranks, detail, paused_detail = self._queries()
        self.assertFalse(kw["meta"]["rules_enabled"])
        self.assertFalse(ranks["rules_enabled"])
        self.assertEqual(detail["rule_hits"], [])

    def test_published_enabled_rules_hits_keywords_ranks_detail(self):
        published = self._publish(enabled=True, rules=self._rules())
        self.assertEqual(published["state"], "published")
        self.assertTrue(published["enabled"])
        kw, ranks, detail, paused_detail = self._queries()

        # ---- keywords 360 ----
        self.assertTrue(kw["meta"]["rules_enabled"])
        self.assertEqual(kw["meta"]["ruleset"]["owner"], "common")
        self.assertEqual(kw["meta"]["ruleset"]["id"], published["id"])
        krows = {r["term"]: r for r in kw["rows"]}
        demo = krows["demo term"]
        self.assertTrue(demo["rules_enabled"])
        self.assertEqual({h["rule_id"] for h in demo["rule_hits"]}, {"R1", "R2"})
        for hit in demo["rule_hits"]:
            self.assertIn("rule_name", hit)
            self.assertIn("action", hit)
            self.assertTrue(hit["why"])
            self.assertFalse(hit["observation_only"])
            self.assertEqual(hit["entity"], "关键词")
            self.assertEqual(hit["campaign_id"], "C1")
        # 不同命中不重复
        self.assertEqual(len(demo["rule_hits"]), len({(h["rule_id"], h["row_id"], h["action"]) for h in demo["rule_hits"]}))
        # 已暂停保护：满足条件但不命中
        self.assertTrue(krows["paused term"]["rules_enabled"])
        self.assertEqual(krows["paused term"]["rule_hits"], [])
        # 不满足条件不命中
        self.assertEqual(krows["low click term"]["rule_hits"], [])
        # 商品定向 / 自动广告独立归属，不混入关键词行
        conn = self.read_conn()
        try:
            auto = {r["term"]: r for r in keywords_mod.query_keywords(
                conn, scope_id=SCOPE_ID, day="2027-01-03", entity="auto"
            )["rows"]}
            targeting = {r["term"]: r for r in keywords_mod.query_keywords(
                conn, scope_id=SCOPE_ID, day="2027-01-03", entity="targeting"
            )["rows"]}
        finally:
            conn.close()
        self.assertEqual({h["rule_id"] for h in auto["close-match"]["rule_hits"]}, {"R1", "R2"})
        self.assertTrue(all(h["entity"] == "商品定向" for h in auto["close-match"]["rule_hits"]))
        asin_hits = targeting['asin="B0DEMO0099"']["rule_hits"]
        self.assertEqual({h["rule_id"] for h in asin_hits}, {"R1", "R2"})
        self.assertTrue(all(h["entity"] == "商品定向" for h in asin_hits))
        self.assertTrue(all(h["entity"] == "关键词" for h in demo["rule_hits"]))

        # ---- ranks ----
        self.assertTrue(ranks["rules_enabled"])
        self.assertEqual(ranks["ruleset"]["id"], published["id"])
        rrows = {r["term"]: r for r in ranks["rows"]}
        demo_ranks = rrows["demo term"]["rule_hits"]
        self.assertEqual({h["rule_id"] for h in demo_ranks}, {"R1", "R2", "O1"})
        obs = [h for h in demo_ranks if h["rule_id"] == "O1"]
        self.assertEqual(len(obs), 1)
        self.assertEqual(obs[0]["action"], "observe")
        self.assertTrue(obs[0]["observation_only"])
        self.assertEqual(obs[0]["kind"], "natural_observe")
        self.assertIsNone(obs[0].get("proposed"))
        action_hits = [h for h in demo_ranks if not h["observation_only"]]
        self.assertEqual({h["action"] for h in action_hits}, {"lower_bid", "pause"})
        # variant term 只有自然位观察规则（无广告关键词行）→ 仅观察信息，不产生上传动作
        var_hits = rrows["variant term"]["rule_hits"]
        self.assertEqual({h["rule_id"] for h in var_hits}, {"O1"})
        self.assertTrue(all(h["observation_only"] and h["action"] == "observe" for h in var_hits))

        # ---- detail ----
        self.assertTrue(detail["rules_enabled"])
        self.assertEqual({h["rule_id"] for h in detail["rule_hits"]}, {"R1", "R2"})
        self.assertEqual(detail["ruleset"]["id"], published["id"])
        # 暂停保护在详情同样无命中
        self.assertTrue(paused_detail["rules_enabled"])
        self.assertEqual(paused_detail["rule_hits"], [])

    def test_product_ruleset_priority_and_fallback_common(self):
        # 先发布 common 规则，再发布产品专属规则（订单>0 提高竞价 5%）
        common_rs = self._publish(owner="common", enabled=True, rules=self._rules()[:1])
        product_rules = [{
            "id": "P1", "name": "订单数>0 → 提高竞价 5%",
            "entities": ["关键词", "商品定向"], "action": "提高竞价", "adj_percent": 5,
            "conditions": [{"field": "订单数量", "op": ">", "value": 0}],
        }]
        product_rs = self._publish(owner="DEMO01", enabled=True, rules=product_rules)
        conn = self.read_conn()
        try:
            kw = keywords_mod.query_keywords(conn, scope_id=SCOPE_ID, day="2027-01-03")
        finally:
            conn.close()
        self.assertTrue(kw["meta"]["rules_enabled"])
        self.assertEqual(kw["meta"]["ruleset"]["owner"], "DEMO01")
        self.assertEqual(kw["meta"]["ruleset"]["id"], product_rs["id"])
        self.assertEqual(kw["meta"]["ruleset"]["source"], "product")
        krows = {r["term"]: r for r in kw["rows"]}
        # 产品专属规则只命中 order term；demo term 不再命中 common R1
        self.assertEqual({h["rule_id"] for h in krows["order term"]["rule_hits"]}, {"P1"})
        self.assertEqual(krows["demo term"]["rule_hits"], [])
        # 产品专属发布但禁用（settings rules.enabled=false）→ 不回退 common，整体空
        self._publish(owner="DEMO01", enabled=False, rules=product_rules)
        conn = self.read_conn()
        try:
            kw2 = keywords_mod.query_keywords(conn, scope_id=SCOPE_ID, day="2027-01-03")
        finally:
            conn.close()
        self.assertFalse(kw2["meta"]["rules_enabled"])
        self.assertTrue(all(r["rule_hits"] == [] for r in kw2["rows"]))
        # 仅 common 发布启用（另一范围/产品无专属）→ 回退 common
        self.add_scope("S_OTHER", "OTHER01")
        self._execute(
            "INSERT INTO rule_set (id, owner, ver, created_at, state, rules_json) VALUES (?, 'OTHER01', 1, '', 'archived', '{}')",
            ("RS_ARCH",),
        )
        self._execute("UPDATE settings SET value_json = 'true' WHERE key = 'rules.enabled'")
        conn = self.read_conn()
        try:
            kw3 = keywords_mod.query_keywords(conn, scope_id="S_OTHER", day="2027-01-03")
        finally:
            conn.close()
        # 该范围无数据，但仍选中 common 已发布启用规则集（回退生效）
        self.assertTrue(kw3["meta"]["rules_enabled"])
        self.assertEqual(kw3["meta"]["ruleset"]["id"], common_rs["id"])
        self.assertEqual(kw3["meta"]["ruleset"]["source"], "common")


if __name__ == "__main__":
    unittest.main(verbosity=2)

# -*- coding: utf-8 -*-
"""T3 接口测试（只读查询 + 重点词 + 真实导入链路联调）。

运行::

    python tests/v4/test_api.py
"""

from __future__ import annotations

import csv
import io
import sys
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
REPO_ROOT = HERE.parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from conftest import http_request, multipart_body, start_server  # noqa: E402
from fixtures import imports_fixtures as F  # noqa: E402
from fixtures.generator import xlsx_bytes  # noqa: E402
from test_queries import QueryTestCase, SCOPE_ID  # noqa: E402


class ApiTestCase(QueryTestCase):
    """直接注入合成数据的 HTTP 接口测试基类。"""

    def setUp(self):
        super().setUp()
        from aoas_ads.api.app import LocalApplication

        self.app = LocalApplication(self.config, clock=self.clock, initialize=False)
        self.server = start_server(self.app)
        self.addCleanup(self._stop_server)

    def _stop_server(self):
        try:
            self.server.stop()
        finally:
            time.sleep(0.05)

    def api(self, method, path, *, body=None, headers=None, token=True, timeout=10.0):
        return http_request(
            self.server.port,
            method,
            path,
            token=self.server.token if token else None,
            body=body,
            headers=headers,
            timeout=timeout,
        )

    def seed_basic(self):
        """2027-01-03 广告（活动+关键词）+ SIF + 2027-01-02 广告/ SIF。"""
        snap = self.add_snapshot("ads", "2027-01-03", "2027-01-03")
        self.add_campaign_row(snap, "C1", "C1", (1000, 20, 10, 40, 2))
        self.add_campaign_row(snap, "C2", "C2", (500, 10, 8, 0, 0))
        self.add_ad_row(snap, term="demo term", raw_term="demo term", campaign_id="C1", match_type="精准",
                        impressions=1000, clicks=20, spend=10, sales=40, orders=2, bid=1.0)
        self.add_ad_row(snap, term="demo term", raw_term="DEMO TERM", campaign_id="C2", match_type="广泛",
                        impressions=500, clicks=10, spend=8, sales=0, orders=0, bid=0.8)
        sif_d = self.add_snapshot("sif", "2027-01-03", "2027-01-03")
        self.add_rank(sif_d, "demo term", 18, variant="B0DEMO001", aba_rank=43000)
        self.add_rank(sif_d, "sif only term", 46, variant="B0ONLY0001")
        sif_prev = self.add_snapshot("sif", "2027-01-02", "2027-01-02")
        self.add_rank(sif_prev, "demo term", 24, variant="B0DEMO001", aba_rank=43000)
        return snap, sif_d


class TestDashboardApi(ApiTestCase):
    def setUp(self):
        super().setUp()
        self.snap, self.sif_d = self.seed_basic()

    def test_scopes_overview_http_T06(self):
        scopes = self.api("GET", "/api/v1/scopes")
        self.assertEqual(scopes.status, 200, scopes.text)
        items = scopes.json()["scopes"]
        entry = [s for s in items if s["scope_id"] == SCOPE_ID][0]
        self.assertEqual(entry["product"], "DEMO01")
        self.assertEqual(entry["latest_ad_day"], "2027-01-03")
        self.assertEqual(entry["latest_sif_day"], "2027-01-03")
        self.assertEqual(entry["sif_days"], ["2027-01-02", "2027-01-03"])
        self.assertEqual(entry["ad_windows"], [{"start_day": "2027-01-03", "end_day": "2027-01-03", "days": 1}])

        resp = self.api("GET", f"/api/v1/overview?scope_id={SCOPE_ID}")
        self.assertEqual(resp.status, 200, resp.text)
        data = resp.json()
        self.assertEqual(data["day"], "2027-01-03")
        self.assertEqual(data["layer"], "campaign")
        self.assertEqual(data["totals"]["clicks"]["value"], 30)
        self.assertEqual(data["totals"]["spend_u"]["value"], 18_000_000)
        self.assertAlmostEqual(data["totals"]["ctr"]["value"], 0.02)
        self.assertAlmostEqual(data["totals"]["cvr"]["value"], 0.0666666667)
        self.assertEqual(data["totals"]["cpc_u"]["value"], 600000.0)
        self.assertAlmostEqual(data["totals"]["acos"]["value"], 0.45)
        self.assertAlmostEqual(data["totals"]["roas"]["value"], 2.2222222222)
        self.assertFalse(data["window_mismatch"])
        self.assertEqual(data["tracked_rank_moves"]["total"], 0)
        self.assertEqual(data["coverage"]["missing_days"], ["2026-12-28", "2026-12-29", "2026-12-30", "2026-12-31", "2027-01-01"])
        self.assertEqual(len(data["trend"]["x"]), 7)
        self.assertIn("2027-01-03", data["trend"]["x"])
        self.assertEqual(data["trend"]["ad_metrics"]["clicks"]["values"][-1], 30)
        self.assertIsNone(data["trend"]["ad_metrics"]["clicks"]["values"][0])
        self.assertEqual(data["available"]["days"], ["2027-01-02", "2027-01-03"])

    def test_sif_only_overview_http_D01a(self):
        self.add_scope("S_SIFONLY", "DEMO09")
        self.add_snapshot("sif", "2027-01-02", "2027-01-02", scope_id="S_SIFONLY")
        self.add_snapshot("sif", "2027-01-03", "2027-01-03", scope_id="S_SIFONLY")
        prev_snap = self.query("SELECT id FROM snapshot WHERE scope_id='S_SIFONLY' AND start_day='2027-01-02'")[0]["id"]
        cur_snap = self.query("SELECT id FROM snapshot WHERE scope_id='S_SIFONLY' AND start_day='2027-01-03'")[0]["id"]
        self.add_rank(prev_snap, "demo term", 24, variant="B0DEMO001")
        self.add_rank(cur_snap, "demo term", 18, variant="B0DEMO001")
        put = self.api("PUT", "/api/v1/tracked", body={"scope_id": "S_SIFONLY", "term": "demo term", "note": "仅SIF"})
        self.assertEqual(put.status, 200, put.text)
        resp = self.api("GET", "/api/v1/overview?scope_id=S_SIFONLY&day=2027-01-03")
        self.assertEqual(resp.status, 200, resp.text)
        ov = resp.json()
        self.assertIsNone(ov["window"])
        self.assertEqual(ov["layer"], "none")
        self.assertFalse(ov["ads"]["available"])
        self.assertEqual(ov["ads"]["reason"], "no_data")
        self.assertEqual(ov["totals"]["clicks"], {"value": None, "na_reason": "no_data"})
        self.assertIsNone(ov["compare_totals"])
        self.assertIn("NO_ADS_DATA", [w["code"] for w in ov["warnings"]])
        self.assertEqual(ov["tracked_rank_moves"]["total"], 1)
        self.assertEqual(ov["tracked_rank_moves"]["improved"], 1)
        self.assertEqual(ov["tracked_rank_moves"]["compare_day"], "2027-01-02")
        self.assertEqual(ov["available"]["days"], ["2027-01-02", "2027-01-03"])
        self.assertEqual(ov["available"]["windows"], [])
        self.assertEqual(ov["coverage"]["ad_days_available"], 0)
        self.assertEqual(ov["coverage"]["sif_days_available"], 2)
        # 关键字列表/自然位在仅 SIF 范围仍可查询（200）
        kw = self.api("GET", "/api/v1/keywords?scope_id=S_SIFONLY&day=2027-01-03")
        self.assertEqual(kw.status, 200, kw.text)
        rows = {r["term"]: r for r in kw.json()["rows"]}
        self.assertEqual(rows["demo term"]["ads"]["clicks"], {"value": None, "na_reason": "no_data"})
        self.assertEqual(rows["demo term"]["rank"]["position"], 18)
        ranks = self.api("GET", "/api/v1/ranks?scope_id=S_SIFONLY&day=2027-01-03")
        self.assertEqual(ranks.status, 200, ranks.text)
        self.assertEqual({r["term"] for r in ranks.json()["rows"]}, {"demo term"})

    def test_overview_errors_http(self):
        unavailable = self.api("GET", f"/api/v1/overview?scope_id={SCOPE_ID}&window_days=7")
        self.assertEqual(unavailable.status, 422)
        err = unavailable.json()["error"]
        self.assertEqual(err["code"], "window_unavailable")
        self.assertTrue(err["message"])
        self.assertTrue(err["hint"])
        self.assertTrue(err.get("trace_id"))
        self.assertIn("available_windows", err)
        self.assertIn({"start_day": "2027-01-03", "end_day": "2027-01-03", "days": 1}, err["available_windows"])

        missing_scope = self.api("GET", "/api/v1/overview")
        self.assertEqual(missing_scope.status, 400)
        self.assertEqual(missing_scope.json()["error"]["code"], "SCOPE_REQUIRED")
        unknown_scope = self.api("GET", "/api/v1/overview?scope_id=S_NOPE")
        self.assertEqual(unknown_scope.status, 404)
        self.assertEqual(unknown_scope.json()["error"]["code"], "SCOPE_NOT_FOUND")
        bad_day = self.api("GET", f"/api/v1/overview?scope_id={SCOPE_ID}&day=2027/13/40")
        self.assertEqual(bad_day.status, 400)
        self.assertEqual(bad_day.json()["error"]["code"], "INVALID_DAY")
        bad_window = self.api("GET", f"/api/v1/overview?scope_id={SCOPE_ID}&window_days=abc")
        self.assertEqual(bad_window.status, 400)
        unauthorized = self.api("GET", f"/api/v1/overview?scope_id={SCOPE_ID}", token=False)
        self.assertEqual(unauthorized.status, 401)

    def test_keywords_and_detail_http_T06_T07_T08(self):
        resp = self.api("GET", f"/api/v1/keywords?scope_id={SCOPE_ID}&day=2027-01-03")
        self.assertEqual(resp.status, 200, resp.text)
        data = resp.json()
        self.assertEqual(data["total"], 2)
        self.assertEqual(data["sort"], "spend_u")
        self.assertEqual(data["order"], "desc")
        rows = {r["term"]: r for r in data["rows"]}
        demo = rows["demo term"]
        self.assertEqual(demo["ads"]["clicks"]["value"], 30)
        self.assertEqual(demo["ads"]["spend_u"]["value"], 18_000_000)
        self.assertEqual(demo["rank"]["position"], 18)
        self.assertEqual(demo["rank"]["compare_position"], 24)
        self.assertEqual(demo["rank"]["change"], 6)
        self.assertEqual(demo["rank"]["change_status"], "up")
        self.assertEqual(demo["rank"]["seven_day"]["avg"], 21.0)
        self.assertEqual(demo["rank"]["variant_count"], 1)
        self.assertTrue(demo["inservice"]["active"])
        self.assertEqual(demo["inservice"]["campaign_ids"], ["C1", "C2"])
        self.assertTrue(demo["inservice"]["multi_campaign"])
        self.assertEqual(demo["inservice"]["hover_note"], "在多个广告活动中")
        self.assertEqual(demo["value_tier"], "高")
        self.assertFalse(demo["rules_enabled"])
        sif_only = rows["sif only term"]
        self.assertEqual(sif_only["ads"]["clicks"], {"value": None, "na_reason": "no_data"})
        self.assertEqual(sif_only["rank"]["position"], 46)
        self.assertEqual(sif_only["inservice"]["reason"], "not_appeared")
        # 筛选与分页/排序
        filtered = self.api(
            "GET",
            f"/api/v1/keywords?scope_id={SCOPE_ID}&day=2027-01-03&q=only&inservice=inactive&rank_change=missing_prev"
            "&sort=term&order=asc&page=1&page_size=10",
        )
        self.assertEqual(filtered.status, 200, filtered.text)
        payload = filtered.json()
        self.assertEqual(payload["total"], 1)
        self.assertEqual(payload["rows"][0]["term"], "sif only term")
        self.assertEqual(payload["page_size"], 10)
        self.assertEqual(payload["sort"], "term")
        # 自动/商品定向独立
        auto = self.api("GET", f"/api/v1/keywords?scope_id={SCOPE_ID}&day=2027-01-03&entity=auto")
        self.assertEqual(auto.status, 200, auto.text)
        self.assertEqual(auto.json()["total"], 0)
        self.assertEqual(auto.json()["meta"]["entity"], "auto")
        # 详情
        detail = self.api("GET", f"/api/v1/keywords/detail?scope_id={SCOPE_ID}&term=demo+term&day=2027-01-03")
        self.assertEqual(detail.status, 200, detail.text)
        d = detail.json()
        self.assertEqual(d["term"], "demo term")
        self.assertEqual(d["compare_day"], "2027-01-02")
        self.assertEqual(len(d["ads"]["by_day"]), 7)
        self.assertEqual(len(d["ads"]["breakdown"]), 2)
        self.assertEqual(len(d["ranks"]["by_day"]), 7)
        self.assertEqual(d["ranks"]["seven_day"]["avg"], 21.0)
        self.assertEqual(len(d["inservice"]["history"]), 7)
        self.assertFalse(d["rules_enabled"])
        # 错误
        missing_term = self.api("GET", f"/api/v1/keywords/detail?scope_id={SCOPE_ID}&day=2027-01-03")
        self.assertEqual(missing_term.status, 400)
        self.assertEqual(missing_term.json()["error"]["code"], "TERM_REQUIRED")
        not_found = self.api("GET", f"/api/v1/keywords/detail?scope_id={SCOPE_ID}&term=no+such+term&day=2027-01-03")
        self.assertEqual(not_found.status, 404)
        self.assertEqual(not_found.json()["error"]["code"], "TERM_NOT_FOUND")
        bad_entity = self.api("GET", f"/api/v1/keywords?scope_id={SCOPE_ID}&entity=bogus")
        self.assertEqual(bad_entity.status, 400)

    def test_rule_hits_http_after_publish_and_disabled(self):
        rules = [
            {
                "id": "R1", "name": "点击量≥10 → 降低竞价 10%",
                "entities": ["关键词", "商品定向"], "action": "降低竞价", "adj_percent": 10,
                "conditions": [{"field": "点击量", "op": ">=", "value": 10}],
            },
            {
                "id": "O1", "name": "自然位≤20 观察",
                "entities": ["关键词", "商品定向"], "action": "观察", "scope": "natural",
                "rank_condition": {"op": "<=", "position": 20},
            },
        ]
        # 发布前：第一阶段行为为空/false
        kw0 = self.api("GET", f"/api/v1/keywords?scope_id={SCOPE_ID}&day=2027-01-03").json()
        self.assertFalse(kw0["meta"]["rules_enabled"])
        self.assertTrue(all(r["rule_hits"] == [] and r["rules_enabled"] is False for r in kw0["rows"]))
        # 创建并发布启用规则集
        create = self.api("POST", "/api/v1/rulesets", body={
            "owner": "common", "name": "看板命中测试", "enabled": True, "rules": rules,
        })
        self.assertEqual(create.status, 200, create.text)
        ruleset = create.json()
        pub = self.api("POST", f"/api/v1/rulesets/{ruleset['id']}/publish", body={})
        self.assertEqual(pub.status, 200, pub.text)
        self.assertTrue(pub.json()["enabled"])

        kw = self.api("GET", f"/api/v1/keywords?scope_id={SCOPE_ID}&day=2027-01-03")
        self.assertEqual(kw.status, 200, kw.text)
        kj = kw.json()
        self.assertTrue(kj["meta"]["rules_enabled"])
        self.assertEqual(kj["meta"]["ruleset"]["id"], ruleset["id"])
        rows = {r["term"]: r for r in kj["rows"]}
        demo = rows["demo term"]
        self.assertTrue(demo["rules_enabled"])
        self.assertEqual({h["rule_id"] for h in demo["rule_hits"]}, {"R1"})
        hit = demo["rule_hits"][0]
        self.assertEqual(hit["action"], "lower_bid")
        self.assertEqual(hit["action_label"], "降低竞价")
        self.assertTrue(hit["rule_name"] and hit["why"])
        self.assertEqual({h["campaign_id"] for h in demo["rule_hits"]}, {"C1", "C2"})
        self.assertTrue(all(h.get("proposed") for h in demo["rule_hits"]))
        self.assertEqual(rows["sif only term"]["rule_hits"], [])

        ranks = self.api("GET", f"/api/v1/ranks?scope_id={SCOPE_ID}&day=2027-01-03")
        self.assertEqual(ranks.status, 200, ranks.text)
        rj = ranks.json()
        self.assertTrue(rj["rules_enabled"])
        self.assertEqual(rj["ruleset"]["id"], ruleset["id"])
        rrows = {r["term"]: r for r in rj["rows"]}
        demo_hits = rrows["demo term"]["rule_hits"]
        self.assertEqual({h["rule_id"] for h in demo_hits}, {"R1", "O1"})
        obs = [h for h in demo_hits if h["rule_id"] == "O1"][0]
        self.assertTrue(obs["observation_only"])
        self.assertEqual(obs["action"], "observe")
        self.assertIsNone(obs.get("proposed"))
        # sif only term 名次 46 > 20，不满足自然位观察条件；无广告关键词行 → 无命中
        self.assertEqual(rrows["sif only term"]["rule_hits"], [])

        detail = self.api("GET", f"/api/v1/keywords/detail?scope_id={SCOPE_ID}&term=demo+term&day=2027-01-03")
        self.assertEqual(detail.status, 200, detail.text)
        dj = detail.json()
        self.assertTrue(dj["rules_enabled"])
        self.assertEqual({h["rule_id"] for h in dj["rule_hits"]}, {"R1"})

        # 发布禁用版本 → rules.enabled=false → 回到空/false
        create2 = self.api("POST", "/api/v1/rulesets", body={
            "owner": "common", "name": "禁用版本", "enabled": False, "rules": rules,
        })
        self.assertEqual(create2.status, 200, create2.text)
        pub2 = self.api("POST", f"/api/v1/rulesets/{create2.json()['id']}/publish", body={})
        self.assertEqual(pub2.status, 200, pub2.text)
        kw_off = self.api("GET", f"/api/v1/keywords?scope_id={SCOPE_ID}&day=2027-01-03").json()
        self.assertFalse(kw_off["meta"]["rules_enabled"])
        self.assertTrue(all(r["rule_hits"] == [] and r["rules_enabled"] is False for r in kw_off["rows"]))
        ranks_off = self.api("GET", f"/api/v1/ranks?scope_id={SCOPE_ID}&day=2027-01-03").json()
        self.assertFalse(ranks_off["rules_enabled"])
        self.assertTrue(all(r["rule_hits"] == [] for r in ranks_off["rows"]))
        detail_off = self.api("GET", f"/api/v1/keywords/detail?scope_id={SCOPE_ID}&term=demo+term&day=2027-01-03").json()
        self.assertFalse(detail_off["rules_enabled"])
        self.assertEqual(detail_off["rule_hits"], [])

    def test_ranks_http_T07(self):
        resp = self.api(
            "GET",
            f"/api/v1/ranks?scope_id={SCOPE_ID}&day=2027-01-03&compare_day=2027-01-02",
        )
        self.assertEqual(resp.status, 200, resp.text)
        data = resp.json()
        self.assertEqual(data["day"], "2027-01-03")
        self.assertEqual(data["compare_day"], "2027-01-02")
        self.assertEqual(data["view"], "product")
        self.assertEqual(data["counts"]["up"], 1)
        self.assertEqual(data["total"], 2)
        self.assertTrue(data["coverage"]["sif_day_available"])
        self.assertTrue(data["coverage"]["compare_day_available"])
        self.assertEqual(data["coverage"]["seven_day_window"]["days"], 7)
        rows = {r["term"]: r for r in data["rows"]}
        demo = rows["demo term"]
        self.assertEqual(demo["position"], 18)
        self.assertEqual(demo["compare_position"], 24)
        self.assertEqual(demo["change"], 6)
        self.assertEqual(demo["change_status"], "up")
        self.assertEqual(demo["seven_day"]["best"], 18)
        self.assertEqual(demo["seven_day"]["worst"], 24)
        self.assertAlmostEqual(demo["seven_day"]["avg"], 21.0)
        self.assertEqual(demo["seven_day"]["change"], None)
        self.assertEqual(demo["seven_day"]["ranked_days"], 2)
        self.assertEqual(demo["seven_day"]["collected_days"], 2)
        self.assertEqual(demo["seven_day"]["missing_days"], 5)
        self.assertEqual(demo["value"]["score"], 5)
        self.assertEqual(demo["value"]["tier"], "高")
        self.assertTrue(demo["inservice"]["active"])
        self.assertFalse(demo["tracked"]["is_tracked"])
        self.assertFalse(demo["rules_enabled"])
        # 过滤/排序/分页
        only_tracked = self.api("GET", f"/api/v1/ranks?scope_id={SCOPE_ID}&day=2027-01-03&tracked=true")
        self.assertEqual(only_tracked.status, 200)
        self.assertEqual(only_tracked.json()["total"], 0)
        sorted_resp = self.api(
            "GET",
            f"/api/v1/ranks?scope_id={SCOPE_ID}&day=2027-01-03&q=sif&rank_change=missing_prev&sort=term&order=asc",
        )
        self.assertEqual(sorted_resp.status, 200, sorted_resp.text)
        payload = sorted_resp.json()
        self.assertEqual([r["term"] for r in payload["rows"]], ["sif only term"])
        self.assertEqual(payload["counts"]["missing_prev"], 1)  # counts 基于 q 过滤后、rank_change 过滤前
        self.assertEqual(payload["counts"]["up"], 0)
        # 错误
        bad_view = self.api("GET", f"/api/v1/ranks?scope_id={SCOPE_ID}&view=variant")
        self.assertEqual(bad_view.status, 400)
        self.assertEqual(bad_view.json()["error"]["code"], "VARIANT_REQUIRED")
        bad_sort = self.api("GET", f"/api/v1/ranks?scope_id={SCOPE_ID}&sort=nope")
        self.assertEqual(bad_sort.status, 400)
        self.assertEqual(bad_sort.json()["error"]["code"], "INVALID_SORT")
        bad_page = self.api("GET", f"/api/v1/ranks?scope_id={SCOPE_ID}&page_size=9999")
        self.assertEqual(bad_page.status, 400)
        bad_tier = self.api("GET", f"/api/v1/ranks?scope_id={SCOPE_ID}&value_tier=%E8%B6%85%E9%AB%98")
        self.assertEqual(bad_tier.status, 400)


class TestTrackedApi(ApiTestCase):
    def setUp(self):
        super().setUp()
        self.snap, self.sif_d = self.seed_basic()

    def test_tracked_crud_and_export_http(self):
        put = self.api("PUT", "/api/v1/tracked", body={
            "scope_id": SCOPE_ID, "term": "Demo  Term", "label": "DEMO TERM", "tag": "重点",
            "enabled": True, "note": "重点盯", "since_day": "2027-01-01",
        })
        self.assertEqual(put.status, 200, put.text)
        item = put.json()
        self.assertEqual(item["term"], "demo term")
        self.assertEqual(item["label"], "DEMO TERM")
        self.assertTrue(item["enabled"])
        self.assertEqual(item["note"], "重点盯")
        # 重复 PUT 同键为更新
        put2 = self.api("PUT", "/api/v1/tracked", body={
            "scope_id": SCOPE_ID, "term": "demo term", "enabled": False, "note": "停用",
        })
        self.assertEqual(put2.status, 200)
        self.assertFalse(put2.json()["enabled"])
        self.assertEqual(put2.json()["label"], "DEMO TERM")
        listing = self.api("GET", f"/api/v1/tracked?scope_id={SCOPE_ID}&include_disabled=true")
        self.assertEqual(listing.status, 200, listing.text)
        self.assertEqual(listing.json()["total"], 1)
        enabled_only = self.api("GET", f"/api/v1/tracked?scope_id={SCOPE_ID}&include_disabled=false")
        self.assertEqual(enabled_only.json()["total"], 0)
        # 再启用并验证看板联动
        self.api("PUT", "/api/v1/tracked", body={"scope_id": SCOPE_ID, "term": "demo term", "enabled": True})
        ranks_resp = self.api("GET", f"/api/v1/ranks?scope_id={SCOPE_ID}&day=2027-01-03&tracked=true")
        self.assertEqual(ranks_resp.status, 200, ranks_resp.text)
        self.assertEqual([r["term"] for r in ranks_resp.json()["rows"]], ["demo term"])
        self.assertTrue(ranks_resp.json()["rows"][0]["tracked"]["is_tracked"])
        overview = self.api("GET", f"/api/v1/overview?scope_id={SCOPE_ID}&day=2027-01-03&compare_day=2027-01-02")
        moves = overview.json()["tracked_rank_moves"]
        self.assertEqual(moves["improved"], 1)
        self.assertEqual(moves["total"], 1)
        self.assertEqual(moves["day"], "2027-01-03")
        self.assertEqual(moves["compare_day"], "2027-01-02")
        # 导出 csv/xlsx
        csv_resp = self.api("GET", f"/api/v1/tracked/export?scope_id={SCOPE_ID}&format=csv")
        self.assertEqual(csv_resp.status, 200, csv_resp.text)
        self.assertIn("text/csv", csv_resp.headers["content-type"])
        self.assertIn("attachment", csv_resp.headers["content-disposition"])
        self.assertIn("demo term", csv_resp.text)
        xlsx_resp = self.api("GET", f"/api/v1/tracked/export?scope_id={SCOPE_ID}&format=xlsx")
        self.assertEqual(xlsx_resp.status, 200)
        self.assertTrue(xlsx_resp.body.startswith(b"PK"))
        # 错误
        bad_enabled = self.api("PUT", "/api/v1/tracked", body={"scope_id": SCOPE_ID, "term": "demo term", "enabled": "maybe"})
        self.assertEqual(bad_enabled.status, 422)
        missing_scope = self.api("PUT", "/api/v1/tracked", body={"term": "demo term"})
        self.assertEqual(missing_scope.status, 400)
        bad_scope = self.api("PUT", "/api/v1/tracked", body={"scope_id": "S_NOPE", "term": "demo term"})
        self.assertEqual(bad_scope.status, 404)
        bad_json = http_request(
            self.server.port, "PUT", "/api/v1/tracked", token=self.server.token, body="not-json",
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(bad_json.status, 400)
        bad_format = self.api("GET", f"/api/v1/tracked/export?scope_id={SCOPE_ID}&format=pdf")
        self.assertEqual(bad_format.status, 400)
        no_scope_get = self.api("GET", "/api/v1/tracked")
        self.assertEqual(no_scope_get.status, 400)

    def test_tracked_import_http(self):
        csv_bytes = (
            "关键词,备注,启停,生效开始,生效结束\n"
            "demo term,重点词备注,是,2027-01-01,\n"
            "multi term,新增,否,,\n"
            "\n"
        ).encode("utf-8")
        body, content_type = multipart_body(
            fields={"scope_id": SCOPE_ID, "tag": "重点"},
            files={"file": ("tracked.csv", csv_bytes, "text/csv")},
        )
        resp = self.api("POST", "/api/v1/tracked/import", body=body, headers={"Content-Type": content_type})
        self.assertEqual(resp.status, 200, resp.text)
        summary = resp.json()
        self.assertEqual(summary["added"], 2)
        self.assertEqual(summary["updated"], 0)
        self.assertEqual(summary["unchanged"], 0)
        self.assertEqual(summary["skipped"], 1)
        self.assertEqual(summary["total"], 3)
        self.assertEqual(summary["errors"], [])
        # 再导入同文件：全部 unchanged
        resp2 = self.api("POST", "/api/v1/tracked/import", body=body, headers={"Content-Type": content_type})
        summary2 = resp2.json()
        self.assertEqual(summary2["added"], 0)
        self.assertEqual(summary2["updated"], 0)
        self.assertEqual(summary2["unchanged"], 2)
        # 缺少文件/格式
        no_file_body, no_file_ct = multipart_body(fields={"scope_id": SCOPE_ID})
        no_file = self.api("POST", "/api/v1/tracked/import", body=no_file_body, headers={"Content-Type": no_file_ct})
        self.assertEqual(no_file.status, 400)
        bad_body, bad_ct = multipart_body(fields={"scope_id": SCOPE_ID}, files={"file": ("x.pdf", b"%PDF", "application/pdf")})
        bad = self.api("POST", "/api/v1/tracked/import", body=bad_body, headers={"Content-Type": bad_ct})
        self.assertEqual(bad.status, 400)
        self.assertEqual(bad.json()["error"]["code"], "UNSUPPORTED_FILE")
        # xlsx 名单（合成生成）
        sheet = [{"title": "重点词", "rows": [["关键词", "备注"], ["demo term", "xlsx 备注"], ["xlsx new term", "新词"]]}]
        xlsx_data = xlsx_bytes(sheet)
        xbody, xct = multipart_body(fields={"scope_id": SCOPE_ID}, files={"file": ("tracked.xlsx", xlsx_data, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})
        xresp = self.api("POST", "/api/v1/tracked/import", body=xbody, headers={"Content-Type": xct})
        self.assertEqual(xresp.status, 200, xresp.text)
        xsummary = xresp.json()
        self.assertEqual(xsummary["added"], 1)
        self.assertEqual(xsummary["updated"], 1)


class ImportIntegrationTest(unittest.TestCase):
    """使用 T2 真实导入链路（HTTP 预览/确认）后调用 T3 只读接口。"""

    def test_imported_fixtures_end_to_end_T06_T07_T08(self):
        from test_imports import ImportApiTestCase

        class _Runner(ImportApiTestCase):
            def runTest(self_inner):
                pass

        runner = _Runner()
        runner.setUp()
        try:
            ads_batch, _preview = runner.import_ads("ads_S1.xlsx", F.ads_s1_xlsx(), "task3-ads-s1")
            sif_batch, _preview2 = runner.import_sif(
                "sif_history_7d.xlsx", xlsx_bytes(F.sif_history_sheets()), "task3-sif-hist"
            )
            scopes = runner.api("GET", "/api/v1/scopes")
            self.assertEqual(scopes.status, 200, scopes.text)
            entries = [s for s in scopes.json()["scopes"] if s["product"] == "DEMO01"]
            self.assertEqual(len(entries), 1)
            scope_id = entries[0]["scope_id"]
            self.assertEqual(entries[0]["latest_ad_day"], "2027-01-03")
            self.assertEqual(entries[0]["latest_sif_day"], "2027-01-03")
            self.assertEqual(entries[0]["sif_days"], F.SIF_HISTORY_DAYS)

            overview = runner.api("GET", f"/api/v1/overview?scope_id={scope_id}")
            self.assertEqual(overview.status, 200, overview.text)
            ov = overview.json()
            self.assertEqual(ov["day"], "2027-01-03")
            self.assertEqual(ov["layer"], "campaign")
            totals = ov["totals"]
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
            self.assertEqual(ov["coverage"]["missing_days"], ["2026-12-31"])
            self.assertEqual(ov["coverage"]["sif_days_available"], 6)
            self.assertIsNotNone(ov["data_as_of"]["ads_imported_at"])
            self.assertIsNotNone(ov["data_as_of"]["sif_imported_at"])

            kw = runner.api("GET", f"/api/v1/keywords?scope_id={scope_id}&day=2027-01-03")
            self.assertEqual(kw.status, 200, kw.text)
            kwj = kw.json()
            rows = {r["term"]: r for r in kwj["rows"]}
            self.assertIn("demo term", rows)
            self.assertIn("sif only term", rows)
            self.assertIn("variant term", rows)
            demo = rows["demo term"]
            self.assertEqual(demo["label"], "demo term")
            self.assertEqual(demo["match_types"], ["精准", "广泛"])
            self.assertEqual(demo["ads"]["clicks"]["value"], 30)
            self.assertEqual(demo["ads"]["spend_u"]["value"], 18_000_000)
            self.assertEqual(demo["rank"]["position"], 18)
            self.assertEqual(demo["rank"]["compare_position"], 24)
            self.assertEqual(demo["rank"]["change"], 6)
            self.assertEqual(demo["rank"]["change_status"], "up")
            seven = demo["rank"]["seven_day"]
            self.assertEqual(seven["best"], 18)
            self.assertEqual(seven["worst"], 43)
            self.assertAlmostEqual(seven["avg"], 30.8)
            self.assertEqual(seven["change"], 25)
            self.assertEqual(seven["ranked_days"], 5)
            self.assertEqual(seven["collected_days"], 6)
            self.assertEqual(seven["missing_days"], 1)
            self.assertEqual(seven["window_days"], 7)
            self.assertEqual(demo["rank"]["variant_count"], 1)
            self.assertTrue(demo["inservice"]["active"])
            self.assertEqual(demo["inservice"]["campaign_ids"], ["C1", "C2"])
            self.assertEqual(demo["inservice"]["campaign_count"], 2)
            self.assertTrue(demo["inservice"]["multi_campaign"])
            self.assertEqual(demo["inservice"]["hover_note"], "在多个广告活动中")
            sif_only = rows["sif only term"]
            self.assertEqual(sif_only["ads"]["clicks"], {"value": None, "na_reason": "no_data"})
            self.assertEqual(sif_only["rank"]["status"], "ranked")
            self.assertEqual(sif_only["rank"]["position"], 46)
            self.assertFalse(sif_only["inservice"]["active"])
            self.assertEqual(sif_only["inservice"]["reason"], "not_appeared")

            ranks = runner.api("GET", f"/api/v1/ranks?scope_id={scope_id}&day=2027-01-03")
            self.assertEqual(ranks.status, 200, ranks.text)
            rj = ranks.json()
            self.assertEqual(rj["compare_day"], "2027-01-02")
            rrows = {r["term"]: r for r in rj["rows"]}
            self.assertEqual(rrows["demo term"]["position"], 18)
            self.assertEqual(rrows["demo term"]["compare_position"], 24)
            self.assertEqual(rrows["demo term"]["seven_day"]["avg"], 30.8)
            self.assertEqual(rrows["variant term"]["position"], 4)
            self.assertEqual(rrows["variant term"]["variant_count"], 2)
            self.assertEqual(rrows["variant term"]["compare_position"], 5)
            self.assertEqual(rrows["variant term"]["change"], 1)
            self.assertEqual(rrows["variant term"]["change_status"], "up")
            variant_a = runner.api(
                "GET", f"/api/v1/ranks?scope_id={scope_id}&day=2027-01-03&view=variant&variant=B0VAR00001"
            )
            self.assertEqual(variant_a.status, 200, variant_a.text)
            va_rows = {r["term"]: r for r in variant_a.json()["rows"]}
            self.assertEqual(va_rows["variant term"]["position"], 4)
            self.assertEqual(va_rows["variant term"]["compare_position"], 5)

            detail = runner.api(
                "GET", f"/api/v1/keywords/detail?scope_id={scope_id}&term=demo+term&day=2027-01-03"
            )
            self.assertEqual(detail.status, 200, detail.text)
            dj = detail.json()
            self.assertEqual(len(dj["ads"]["breakdown"]), 2)
            self.assertEqual({b["campaign_id"] for b in dj["ads"]["breakdown"]}, {"C1", "C2"})
            c2 = [b for b in dj["ads"]["breakdown"] if b["campaign_id"] == "C2"][0]
            self.assertEqual(c2["metrics"]["acos"]["na_reason"], "zero_denominator")
            self.assertEqual(c2["match_type"], "广泛")
            rank_days = {d["day"]: d for d in dj["ranks"]["by_day"]}
            self.assertEqual(rank_days["2026-12-31"]["status"], "no_daily_sif")
            self.assertFalse(rank_days["2026-12-31"]["has_data"])
            self.assertEqual(rank_days["2027-01-01"]["status"], "not_indexed")
            self.assertTrue(rank_days["2027-01-01"]["has_data"])
            self.assertEqual(rank_days["2027-01-02"]["position"], 24)
            self.assertEqual(rank_days["2027-01-03"]["position"], 18)
            self.assertEqual(dj["ranks"]["seven_day"]["avg"], 30.8)
            self.assertEqual(len(dj["ranks"]["variants"]), 1)
            self.assertEqual(dj["ranks"]["variants"][0]["variant"], F.SIF_DEMO_VARIANT)
            hist = {h["day"]: h for h in dj["inservice"]["history"]}
            self.assertTrue(hist["2027-01-03"]["active"])
            self.assertEqual(hist["2026-12-31"]["reason"], "no_daily_report")
            self.assertFalse(dj["rules_enabled"])

            # 重点词：PUT 后 overview tracked_rank_moves 上升 1
            put = runner.api("PUT", "/api/v1/tracked", body={
                "scope_id": scope_id, "term": "demo term", "tag": "重点", "enabled": True, "note": "演示重点词",
            })
            self.assertEqual(put.status, 200, put.text)
            ov2 = runner.api(
                "GET", f"/api/v1/overview?scope_id={scope_id}&day=2027-01-03&compare_day=2027-01-02"
            ).json()
            moves = ov2["tracked_rank_moves"]
            self.assertEqual(moves["total"], 1)
            self.assertEqual(moves["improved"], 1)
            self.assertEqual(moves["day"], "2027-01-03")
            self.assertEqual(moves["compare_day"], "2027-01-02")
            tracked = runner.api("GET", f"/api/v1/tracked?scope_id={scope_id}").json()
            self.assertEqual(tracked["total"], 1)
            self.assertEqual(tracked["items"][0]["term"], "demo term")
        finally:
            runner.doCleanups()


if __name__ == "__main__":
    unittest.main(verbosity=2)

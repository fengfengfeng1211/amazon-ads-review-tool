# -*- coding: utf-8 -*-
"""T5 独立验收：只读查询 T06/T07/T08 与空态/单侧数据口径。

通过真实导入链路（预览→确认）写入合成夹具，再调用公开 HTTP 查询接口核对数值与口径；
不直接调用查询服务内部函数。
"""
from __future__ import annotations

import sys
import unittest
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
TESTS_V4 = HERE.parent
REPO_ROOT = TESTS_V4.parents[1]
for p in (str(HERE), str(TESTS_V4), str(REPO_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from base import AcceptanceServerCase, S, F, B, xlsx_bytes  # noqa: E402


def key(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def rows_by_term(payload):
    return {r["term"]: r for r in payload["rows"]}


class TestQueryAcceptance(AcceptanceServerCase):
    def test_T06_overview_and_keywords_360_aggregates(self):
        scope_id = self.seed_full()
        # ---- 总览：1500/30/18/40/2 与比率 ----
        ov = self.get_json(f"/api/v1/overview?scope_id={scope_id}")
        self.assertEqual(ov["day"], "2027-01-03")
        self.assertEqual(ov["window"]["label"], "单日")
        self.assertEqual((ov["window"]["start_day"], ov["window"]["end_day"], ov["window"]["days"]),
                         ("2027-01-03", "2027-01-03", 1))
        self.assertEqual(ov["layer"], "campaign")
        self.assertIn("广告活动层", ov["layer_note"])
        t = ov["totals"]
        self.assertEqual(t["impressions"]["value"], 1500)
        self.assertEqual(t["clicks"]["value"], 30)
        self.assertEqual(t["spend_u"]["value"], 18_000_000)
        self.assertEqual(t["sales_u"]["value"], 40_000_000)
        self.assertEqual(t["orders"]["value"], 2)
        self.assertAlmostEqual(t["ctr"]["value"], 0.02, places=9)
        self.assertAlmostEqual(t["cvr"]["value"], 2 / 30, places=9)
        self.assertAlmostEqual(t["cvr"]["value"], 0.0666666667, places=9)
        self.assertEqual(t["cpc_u"]["value"], 600000.0)
        self.assertAlmostEqual(t["acos"]["value"], 0.45, places=9)
        self.assertAlmostEqual(t["roas"]["value"], 2.2222222222, places=9)
        for k in ("impressions", "clicks", "spend_u", "sales_u", "orders", "ctr", "cvr", "cpc_u", "acos", "roas"):
            self.assertIsNone(t[k]["na_reason"], k)
            self.assertIsNotNone(t[k]["value"], k)
        self.assertIsNone(ov["compare_totals"])
        self.assertIsNone(ov["delta"])
        self.assertEqual(ov["scope"]["product"], "DEMO01")
        self.assertEqual(ov["scope"]["currency"], "USD")
        self.assertEqual(ov["coverage"]["ad_days_available"], 1)
        self.assertEqual(ov["coverage"]["sif_days_available"], 6)
        self.assertEqual(ov["coverage"]["missing_days"], ["2026-12-31"])
        self.assertIsNotNone(ov["data_as_of"]["ads_imported_at"])
        self.assertIsNotNone(ov["data_as_of"]["sif_imported_at"])
        self.assertEqual(ov["available"]["days"],
                         ["2026-12-28", "2026-12-29", "2026-12-30", "2027-01-01", "2027-01-02", "2027-01-03"])
        self.assertNotIn("2026-12-31", ov["available"]["days"])
        self.assertIn({"start_day": "2027-01-03", "end_day": "2027-01-03", "days": 1}, ov["available"]["windows"])
        self.assertEqual(len(ov["trend"]["x"]), 7)
        self.assertEqual(ov["trend"]["x"][-1], "2027-01-03")
        self.assertEqual(ov["trend"]["ad_metrics"]["clicks"]["values"][-1], 30)
        self.assertEqual(ov["trend"]["ad_metrics"]["impressions"]["values"][-1], 1500)
        self.assertNotIn(70, ov["trend"]["ad_metrics"]["clicks"]["values"])
        self.assertIn("2026-12-31", ov["trend"]["gaps"])

        # ---- 关键词 360（手动关键词）：聚合两个活动/两个匹配 ----
        kw = self.get_json(f"/api/v1/keywords?scope_id={scope_id}&day=2027-01-03")
        self.assertEqual(kw["total"], 3)
        self.assertEqual(kw["meta"]["entity"], "keyword")
        self.assertFalse(kw["meta"]["rules_enabled"])
        rows = rows_by_term(kw)
        self.assertEqual(set(rows), {"demo term", "sif only term", "variant term"})
        demo = rows["demo term"]
        self.assertEqual(demo["match_types"], ["精准", "广泛"])
        for k, v in {"impressions": 1500, "clicks": 30, "spend_u": 18_000_000, "sales_u": 40_000_000, "orders": 2}.items():
            self.assertEqual(demo["ads"][k]["value"], v, k)
        self.assertAlmostEqual(demo["ads"]["ctr"]["value"], 0.02, places=9)
        self.assertAlmostEqual(demo["ads"]["cvr"]["value"], 2 / 30, places=9)
        self.assertEqual(demo["ads"]["cpc_u"]["value"], 600000.0)
        self.assertAlmostEqual(demo["ads"]["acos"]["value"], 0.45, places=9)
        self.assertAlmostEqual(demo["ads"]["roas"]["value"], 2.2222222222, places=9)
        # 自然位、7 天、价值层级、重点、在投/多活动
        self.assertEqual(demo["rank"]["position"], 18)
        self.assertEqual(demo["rank"]["compare_position"], 24)
        self.assertEqual((demo["rank"]["change"], demo["rank"]["change_status"]), (6, "up"))
        seven = demo["rank"]["seven_day"]
        self.assertEqual((seven["best"], seven["worst"], seven["change"], seven["ranked_days"],
                          seven["collected_days"], seven["missing_days"], seven["window_days"]),
                         (18, 43, 25, 5, 6, 1, 7))
        self.assertAlmostEqual(seven["avg"], 30.8)
        self.assertEqual(demo["value_tier"], "高")
        self.assertTrue(demo["tracked"]["is_tracked"] is False)
        self.assertEqual(demo["rule_hits"], [])
        self.assertFalse(demo["rules_enabled"])
        ins = demo["inservice"]
        self.assertTrue(ins["active"])
        self.assertEqual(ins["reason"], "active")
        self.assertEqual(ins["campaign_ids"], ["C1", "C2"])
        self.assertEqual(ins["campaign_count"], 2)
        self.assertTrue(ins["multi_campaign"])
        self.assertEqual(ins["hover_note"], "在多个广告活动中")
        self.assertEqual({c["campaign_id"] for c in ins["campaigns"]}, {"C1", "C2"})
        self.assertIn(F.C1_NAME, {c["campaign_name"] for c in ins["campaigns"]})
        self.assertIn(F.C2_NAME, {c["campaign_name"] for c in ins["campaigns"]})

        # 只有 SIF 的词：所有广告指标为空+原因，不显示 0；不在投（当天未出现）
        sif_only = rows["sif only term"]
        for metric in ("impressions", "clicks", "spend_u", "sales_u", "orders", "ctr", "cvr", "cpc_u", "acos", "roas"):
            self.assertEqual(sif_only["ads"][metric], {"value": None, "na_reason": "no_data"}, metric)
        self.assertEqual(sif_only["match_types"], [])
        self.assertEqual(sif_only["rank"]["position"], 46)
        self.assertFalse(sif_only["inservice"]["active"])
        self.assertEqual(sif_only["inservice"]["reason"], "not_appeared")
        self.assertIsNone(sif_only["inservice"]["hover_note"])
        # 两个子体的词：无广告但保留行，产品级取子体最优
        variant = rows["variant term"]
        self.assertEqual(variant["rank"]["position"], 4)
        self.assertEqual(variant["rank"]["variant_count"], 2)
        self.assertTrue(all(variant["ads"][m]["value"] is None for m in ("clicks", "spend_u", "acos")))
        self.assertEqual(variant["inservice"]["reason"], "not_appeared")

        # SKU 不重复分摊：汇总 18M 只来自 2 条关键词行，未叠加 2 活动/2 组/4 商品广告行
        self.assertEqual(self.db_count("ad_row", "entity='商品广告'"), 4)
        self.assertEqual(self.db_count("ad_row", "entity='广告活动'"), 2)
        self.assertEqual(self.db_count("ad_row", "entity='关键词'"), 2)
        skus = [r["sku"] for r in self.db_rows("SELECT sku FROM ad_row WHERE entity='商品广告' ORDER BY sku")]
        self.assertEqual(sorted(skus), ["DEMO01_N_L", "DEMO01_N_L", "DEMO01_N_M", "DEMO01_N_M"])
        all_spend = self.db_one("SELECT SUM(spend_u) AS s FROM ad_row")["s"]
        self.assertEqual(all_spend, 72_000_000)  # 四层各自合计一致；不得把各层相加
        self.assertEqual(ov["totals"]["spend_u"]["value"], 18_000_000)
        self.assertEqual(demo["ads"]["spend_u"]["value"], 18_000_000)

        # 下钻仍有两个目标：C1/00101 精准、C2/00102 广泛；A2 ACOS 未定义
        detail = self.get_json(f"/api/v1/keywords/detail?scope_id={scope_id}&term=demo+term&day=2027-01-03")
        self.assertEqual(detail["term"], "demo term")
        self.assertEqual(detail["compare_day"], "2027-01-02")
        self.assertFalse(detail["rules_enabled"])
        self.assertEqual(detail["rule_hits"], [])
        bd = detail["ads"]["breakdown"]
        self.assertEqual(len(bd), 2)
        by_target = {(b["campaign_id"], b["target_id"]): b for b in bd}
        self.assertEqual(set(by_target), {("C1", "00101"), ("C2", "00102")})
        self.assertEqual(by_target[("C1", "00101")]["match_type"], "精准")
        self.assertEqual(by_target[("C2", "00102")]["match_type"], "广泛")
        self.assertEqual(by_target[("C1", "00101")]["metrics"]["clicks"]["value"], 20)
        self.assertEqual(by_target[("C1", "00101")]["metrics"]["spend_u"]["value"], 10_000_000)
        self.assertAlmostEqual(by_target[("C1", "00101")]["metrics"]["acos"]["value"], 0.25, places=9)
        self.assertEqual(by_target[("C2", "00102")]["metrics"]["clicks"]["value"], 10)
        self.assertEqual(by_target[("C2", "00102")]["metrics"]["spend_u"]["value"], 8_000_000)
        a2_acos = by_target[("C2", "00102")]["metrics"]["acos"]
        self.assertIsNone(a2_acos["value"])
        self.assertEqual(a2_acos["na_reason"], "zero_denominator")
        # 明细点击/花费/订单/销售求和等于关键词行聚合
        self.assertEqual(sum(b["metrics"]["clicks"]["value"] for b in bd), 30)
        self.assertEqual(sum(b["metrics"]["spend_u"]["value"] for b in bd), 18_000_000)
        self.assertEqual(sum(b["metrics"]["orders"]["value"] for b in bd), 2)
        self.assertEqual(sum(b["metrics"]["sales_u"]["value"] for b in bd), 40_000_000)

    def test_T07_ranks_two_period_seven_day_and_variant(self):
        scope_id = self.seed_full()
        # ---- 默认对比日、7 天统计、两期变化、产品级口径 ----
        rk = self.get_json(f"/api/v1/ranks?scope_id={scope_id}&day=2027-01-03")
        self.assertEqual(rk["day"], "2027-01-03")
        self.assertEqual(rk["compare_day"], "2027-01-02")
        self.assertEqual(rk["view"], "product")
        self.assertIn("不是父体排名", rk["view_note"])
        self.assertIn("产品级", rk["view_note"])
        self.assertEqual(rk["coverage"]["seven_day_window"],
                         {"start_day": "2026-12-28", "end_day": "2027-01-03", "days": 7})
        self.assertEqual(rk["coverage"]["missing_days"], ["2026-12-31"])
        self.assertTrue(rk["coverage"]["sif_day_available"])
        self.assertTrue(rk["coverage"]["compare_day_available"])
        rows = rows_by_term(rk)
        self.assertEqual(set(rows), {"demo term", "sif only term", "variant term"})
        demo = rows["demo term"]
        self.assertEqual((demo["position"], demo["position_status"]), (18, "ranked"))
        self.assertEqual((demo["compare_position"], demo["compare_status"]), (24, "ranked"))
        self.assertEqual((demo["change"], demo["change_status"], demo["change_label"]), (6, "up", "上升"))
        seven = demo["seven_day"]
        self.assertEqual(seven["best"], 18)
        self.assertEqual(seven["worst"], 43)
        self.assertAlmostEqual(seven["avg"], 30.8, places=6)
        self.assertEqual(seven["change"], 25)      # 43 - 18
        self.assertEqual(seven["ranked_days"], 5)
        self.assertEqual(seven["collected_days"], 6)
        self.assertEqual(seven["missing_days"], 1)
        self.assertEqual(seven["window_days"], 7)
        self.assertEqual((seven["start_day"], seven["end_day"]), ("2026-12-28", "2027-01-03"))
        self.assertEqual(demo["value"], {"score": 5, "tier": "高", "rank_coef": 2, "aba_coef": 3, "na_reason": None})
        # 24 → 18 上升 6
        self.assertEqual(demo["change"], 6)
        # 子体词：产品级=子体最优（A=4 vs B=11），2 个子体，非父体排名
        var = rows["variant term"]
        self.assertEqual((var["position"], var["variant_count"]), (4, 2))
        self.assertEqual({v["variant"] for v in var["variants"]}, {"B0VAR00001", "B0VAR00002"})
        self.assertEqual({v["variant"]: v["position"] for v in var["variants"]}, {"B0VAR00001": 4, "B0VAR00002": 11})
        self.assertEqual((var["compare_position"], var["change"], var["change_status"]), (5, 1, "up"))
        self.assertEqual(var["seven_day"]["best"], 4)
        self.assertEqual(var["seven_day"]["worst"], 13)
        self.assertEqual(var["seven_day"]["ranked_days"], 6)
        self.assertEqual(var["seven_day"]["change"], 4)  # 8 - 4
        # sif only term
        only = rows["sif only term"]
        self.assertEqual((only["position"], only["compare_position"], only["change"], only["change_status"]), (46, 47, 1, "up"))
        self.assertEqual(only["seven_day"]["worst"], 50)
        self.assertEqual(only["seven_day"]["ranked_days"], 5)
        # 在投展示（来自每日广告单日快照，不用 SIF 名次替代）
        self.assertTrue(demo["inservice"]["active"])
        self.assertEqual(demo["inservice"]["hover_note"], "在多个广告活动中")
        self.assertFalse(only["inservice"]["active"])
        self.assertEqual(only["inservice"]["reason"], "not_appeared")

        # ---- 任意两期 ----
        def demo_at(day, compare=None):
            q = f"/api/v1/ranks?scope_id={scope_id}&day={day}"
            if compare:
                q += f"&compare_day={compare}"
            data = self.get_json(q)
            return rows_by_term(data).get("demo term"), data

        r, data = demo_at("2027-01-03", "2026-12-28")
        self.assertEqual((r["position"], r["compare_position"], r["change"], r["change_status"]), (18, 43, 25, "up"))
        r, data = demo_at("2027-01-02", "2026-12-29")
        self.assertEqual((r["position"], r["compare_position"], r["change"], r["change_status"]), (24, 37, 13, "up"))
        # 01-01 来源明示未收录：not_indexed，不写成掉榜
        r, data = demo_at("2027-01-01", "2026-12-30")
        self.assertIsNone(r["position"])
        self.assertEqual((r["position_status"], r["compare_position"], r["change"]), ("not_indexed", 32, None))
        self.assertEqual(r["change_status"], "not_indexed")
        self.assertEqual(r["change_label"], "本期未收录")
        # 01-02 对比 01-01（上期未收录，本期有有效名次）→ 新增
        r, _ = demo_at("2027-01-02", "2027-01-01")
        self.assertEqual((r["position"], r["compare_position"], r["change_status"]), (24, None, "new_indexed"))
        # 01-03 对比 01-01（上期未收录）→ 新增
        r, _ = demo_at("2027-01-03", "2027-01-01")
        self.assertEqual(r["change_status"], "new_indexed")
        # 01-03 对比 2026-12-31（无 SIF 快照）→ 上期缺采集（不同文案，不伪造差值）
        r, data = demo_at("2027-01-03", "2026-12-31")
        self.assertEqual(r["change_status"], "missing_prev")
        self.assertIsNone(r["change"])
        self.assertIsNone(r["compare_position"])
        self.assertEqual(r["compare_status"], "no_daily_sif")
        self.assertFalse(data["coverage"]["compare_day_available"])
        # 本期无 SIF 快照（2026-12-31）+ 重点词仍展示 missing_cur/no_daily_sif，7 天只算有效名次
        S.put_tracked(self.server.port, self.server.token, scope_id=scope_id, term="demo term", label="demo term", note="T07")
        r, data = demo_at("2026-12-31", "2026-12-30")
        self.assertFalse(data["coverage"]["sif_day_available"])
        self.assertEqual(r["position_status"], "no_daily_sif")
        self.assertIsNone(r["position"])
        self.assertEqual(r["no_data_reason"], "no_daily_sif")
        self.assertEqual(r["change_status"], "missing_cur")
        self.assertIsNone(r["change"])
        self.assertEqual(r["compare_position"], 32)
        seven = r["seven_day"]
        self.assertEqual((seven["best"], seven["worst"], seven["ranked_days"], seven["collected_days"],
                          seven["missing_days"], seven["window_days"]), (32, 43, 3, 3, 4, 7))
        self.assertAlmostEqual(seven["avg"], (43 + 37 + 32) / 3, places=3)
        self.assertIsNone(seven["change"])  # D-6 无有效名次，不伪造差值
        self.assertEqual((seven["start_day"], seven["end_day"]), ("2026-12-25", "2026-12-31"))
        self.assertIsNotNone(r["value"]["na_reason"])
        self.assertIsNone(r["value"]["tier"])
        self.assertFalse(r["inservice"]["active"])

        # ---- 子体切换 ----
        va = self.get_json(f"/api/v1/ranks?scope_id={scope_id}&day=2027-01-03&view=variant&variant=B0VAR00001")
        self.assertEqual(va["view"], "variant")
        self.assertEqual(va["variant"], "B0VAR00001")
        self.assertIn("B0VAR00001", va["view_note"])
        self.assertIn("子体口径", va["view_note"])
        va_rows = rows_by_term(va)
        self.assertEqual((va_rows["variant term"]["position"], va_rows["variant term"]["compare_position"],
                          va_rows["variant term"]["change"], va_rows["variant term"]["variant"]),
                         (4, 5, 1, "B0VAR00001"))
        self.assertEqual((va_rows["variant term"]["change_status"]), "up")
        # 未选子体 → 400 VARIANT_REQUIRED
        bad = self.api("GET", f"/api/v1/ranks?scope_id={scope_id}&day=2027-01-03&view=variant")
        self.assertEqual(bad.status, 400)
        self.assertEqual(bad.json()["error"]["code"], "VARIANT_REQUIRED")
        # 另一子体
        vb = self.get_json(f"/api/v1/ranks?scope_id={scope_id}&day=2027-01-03&view=variant&variant=B0VAR00002")
        vb_rows = rows_by_term(vb)
        self.assertEqual((vb_rows["variant term"]["position"], vb_rows["variant term"]["compare_position"],
                          vb_rows["variant term"]["change"]), (11, 12, 1))
        # 不存在的子体 → no_data（不冒充产品级）
        vx = self.get_json(f"/api/v1/ranks?scope_id={scope_id}&day=2027-01-03&view=variant&variant=B0NOPE")
        vx_rows = rows_by_term(vx)
        self.assertEqual(vx_rows["variant term"]["position_status"], "no_data")
        self.assertIsNone(vx_rows["variant term"]["position"])

        # ---- 重点词/筛选/排序/分页/计数 ----
        tracked_only = self.get_json(f"/api/v1/ranks?scope_id={scope_id}&day=2027-01-03&tracked=true")
        self.assertEqual([r["term"] for r in tracked_only["rows"]], ["demo term"])
        self.assertTrue(tracked_only["rows"][0]["tracked"]["is_tracked"])
        self.assertTrue(tracked_only["rows"][0]["tracked"]["enabled"])
        q_only = self.get_json(f"/api/v1/ranks?scope_id={scope_id}&day=2027-01-03&q=variant")
        self.assertEqual([r["term"] for r in q_only["rows"]], ["variant term"])
        ups = self.get_json(f"/api/v1/ranks?scope_id={scope_id}&day=2027-01-03&rank_change=up")
        self.assertEqual(ups["total"], 3)
        self.assertEqual(ups["counts"]["up"], 3)
        # 01-01 对比 01-02：not_indexed（demo/sif only）与 down（variant term 13→5? 5-13=-8）
        ni = self.get_json(f"/api/v1/ranks?scope_id={scope_id}&day=2027-01-01&compare_day=2027-01-02&rank_change=not_indexed")
        self.assertEqual({r["term"] for r in ni["rows"]}, {"demo term", "sif only term"})
        self.assertEqual(ni["counts"]["not_indexed"], 2)
        dn = self.get_json(f"/api/v1/ranks?scope_id={scope_id}&day=2027-01-01&compare_day=2027-01-02&rank_change=down")
        self.assertEqual({r["term"] for r in dn["rows"]}, {"variant term"})
        self.assertEqual(dn["rows"][0]["change"], -8)
        self.assertEqual(dn["rows"][0]["change_label"], "下降")
        # 排序/分页
        sorted_rk = self.get_json(f"/api/v1/ranks?scope_id={scope_id}&day=2027-01-03&sort=term&order=asc&page=1&page_size=2")
        self.assertEqual(sorted_rk["total"], 3)
        self.assertEqual(len(sorted_rk["rows"]), 2)
        self.assertEqual(sorted_rk["sort"], "term")
        self.assertEqual(sorted_rk["order"], "asc")
        page2 = self.get_json(f"/api/v1/ranks?scope_id={scope_id}&day=2027-01-03&sort=term&order=asc&page=2&page_size=2")
        self.assertEqual(len(page2["rows"]), 1)
        # 价值层级筛选（三词当前均为高）与非法枚举
        high = self.get_json(f"/api/v1/ranks?scope_id={scope_id}&day=2027-01-03&value_tier=%E9%AB%98")
        self.assertEqual(high["total"], 3)
        low = self.get_json(f"/api/v1/ranks?scope_id={scope_id}&day=2027-01-03&value_tier=%E4%BD%8E")
        self.assertEqual(low["total"], 0)

        # ---- 总览重点词升降数联动 ----
        ov = self.get_json(f"/api/v1/overview?scope_id={scope_id}&day=2027-01-03&compare_day=2027-01-02")
        moves = ov["tracked_rank_moves"]
        self.assertEqual((moves["improved"], moves["total"], moves["day"], moves["compare_day"]), (1, 1, "2027-01-03", "2027-01-02"))
        S.put_tracked(self.server.port, self.server.token, scope_id=scope_id, term="demo term", enabled=False)
        ov2 = self.get_json(f"/api/v1/overview?scope_id={scope_id}&day=2027-01-03&compare_day=2027-01-02")
        self.assertEqual(ov2["tracked_rank_moves"]["total"], 0)

    def test_T07_value_tier_boundaries_and_aba_filter(self):
        data = xlsx_bytes(B.value_tier_sif_sheets())
        self.import_file("sif_value_tier.xlsx", data, kind="sif", key=key("tier"))
        scope_id = self.scope("DEMO01")["scope_id"]
        rk = self.get_json(f"/api/v1/ranks?scope_id={scope_id}&day=2027-01-06")
        lines = rows_by_term(rk)
        # 默认 ABA<=1,000,000 过滤：boundary g(1000001) / h(1500000) 被过滤；i(缺失 ABA)保留
        self.assertEqual(set(lines), {"boundary a", "boundary b", "boundary c", "boundary d",
                                      "boundary e", "boundary f", "boundary i"})
        expect = {
            "boundary a": (4, 4, 8, "高"),   # 名次 5；ABA 10000
            "boundary b": (3, 3, 6, "高"),   # 名次 6；ABA 10001
            "boundary c": (3, 3, 6, "高"),   # 名次 15；ABA 200000
            "boundary d": (2, 2, 4, "中"),   # 名次 16；ABA 200001
            "boundary e": (2, 2, 4, "中"),   # 名次 48；ABA 500000
            "boundary f": (1, 1, 2, "低"),   # 名次 49；ABA 500001
        }
        for term, (rc, ac, score, tier) in expect.items():
            v = lines[term]["value"]
            self.assertEqual((v["rank_coef"], v["aba_coef"], v["score"], v["tier"]), (rc, ac, score, tier), term)
            self.assertIsNone(v["na_reason"], term)
            self.assertEqual(lines[term]["value_tier"], tier, term)
        # ABA 缺失：层级为空 + 原因（不误判）
        vi = lines["boundary i"]["value"]
        self.assertIsNone(vi["score"])
        self.assertIsNone(vi["tier"])
        self.assertEqual(vi["na_reason"], "missing_field")
        self.assertIsNone(lines["boundary i"]["value_tier"])
        # 无广告数据时在投为不在投并带原因，自然位仍可查
        self.assertFalse(lines["boundary a"]["inservice"]["active"])
        self.assertEqual(lines["boundary a"]["inservice"]["reason"], "no_daily_report")
        # 7 天统计：仅有 01-06 一个采样日，缺数据不补零
        seven = lines["boundary a"]["seven_day"]
        self.assertEqual((seven["best"], seven["worst"], seven["ranked_days"], seven["collected_days"],
                          seven["missing_days"], seven["window_days"]), (5, 5, 1, 1, 6, 7))
        self.assertIsNone(seven["change"])

        # 关闭 ABA 默认过滤：全部 9 词可见，验证过滤依据仅为 ABA 阈值
        all_rk = self.get_json(f"/api/v1/ranks?scope_id={scope_id}&day=2027-01-06&aba_max=")
        all_lines = rows_by_term(all_rk)
        self.assertEqual(len(all_lines), 9)
        self.assertEqual(all_lines["boundary g"]["value"]["tier"], "高")   # 4+1=5
        self.assertEqual(all_lines["boundary g"]["value"]["score"], 5)
        self.assertEqual(all_lines["boundary h"]["value"]["tier"], "中")   # 2+1=3
        self.assertEqual(all_lines["boundary f"]["value"]["tier"], "低")
        # 阈值边界：aba_max=10000 仅含 ABA<=10000 或缺失（a、i）
        lim = self.get_json(f"/api/v1/ranks?scope_id={scope_id}&day=2027-01-06&aba_max=10000")
        self.assertEqual({r["term"] for r in lim["rows"]}, {"boundary a", "boundary i"})
        # 层级筛选（默认过滤下）
        high = self.get_json(f"/api/v1/ranks?scope_id={scope_id}&day=2027-01-06&value_tier=%E9%AB%98")
        self.assertEqual({r["term"] for r in high["rows"]}, {"boundary a", "boundary b", "boundary c"})
        mid = self.get_json(f"/api/v1/ranks?scope_id={scope_id}&day=2027-01-06&value_tier=%E4%B8%AD")
        self.assertEqual({r["term"] for r in mid["rows"]}, {"boundary d", "boundary e"})
        low = self.get_json(f"/api/v1/ranks?scope_id={scope_id}&day=2027-01-06&value_tier=%E4%BD%8E")
        self.assertEqual({r["term"] for r in low["rows"]}, {"boundary f"})

    def test_T08_tracked_single_side_auto_targeting_and_product_switch(self):
        scope_id = self.seed_full()
        self.import_file("ads_side.xlsx", xlsx_bytes(F.ads_side_sheets()), kind="ads", key=key("side"))
        # 只有广告、无 SIF 的词：广告指标可复核，自然位显示无数据且不在投（当天未出现/不在该日）
        kw_0102 = rows_by_term(self.get_json(f"/api/v1/keywords?scope_id={scope_id}&day=2027-01-02"))
        self.assertIn("only ads term", kw_0102)
        only_ads = kw_0102["only ads term"]
        self.assertEqual(only_ads["ads"]["impressions"]["value"], 100)
        self.assertEqual(only_ads["ads"]["clicks"]["value"], 2)
        self.assertEqual(only_ads["ads"]["spend_u"]["value"], 1_000_000)
        self.assertEqual(only_ads["ads"]["orders"]["value"], 0)
        self.assertEqual(only_ads["rank"]["status"], "no_data")
        self.assertIsNone(only_ads["rank"]["position"])
        self.assertEqual(only_ads["rank"]["no_data_reason"], "not_in_sif")
        self.assertTrue(only_ads["inservice"]["active"])
        self.assertEqual(only_ads["inservice"]["campaign_ids"], ["C3"])
        # 无 SIF 目标仍可打开详情/复核
        det_only = self.get_json(f"/api/v1/keywords/detail?scope_id={scope_id}&term=only+ads+term&day=2027-01-02")
        self.assertEqual(len(det_only["ads"]["breakdown"]), 1)
        self.assertEqual(det_only["ads"]["breakdown"][0]["campaign_id"], "C3")
        self.assertEqual(det_only["ads"]["breakdown"][0]["target_id"], "00301")
        self.assertEqual(det_only["ranks"]["seven_day"]["ranked_days"], 0)
        self.assertIsNone(det_only["ranks"]["seven_day"]["best"])
        self.assertIsNone(det_only["ranks"]["seven_day"]["avg"])
        self.assertEqual(det_only["ranks"]["seven_day"]["collected_days"], 5)  # 12-28/29/30、01-01、01-02
        self.assertEqual(det_only["ranks"]["seven_day"]["missing_days"], 2)    # 12-27、12-31
        self.assertTrue(det_only["inservice"]["history"][-1]["active"])
        # 无广告的词（SIF only）：可加入重点词并追踪
        tracked_item = S.put_tracked(self.server.port, self.server.token, scope_id=scope_id,
                                     term="sif only term", label="SIF ONLY TERM", note="仅 SIF 跟踪")
        self.assertTrue(tracked_item["term"] == "sif only term")
        tracked_ranks = self.get_json(f"/api/v1/ranks?scope_id={scope_id}&day=2027-01-03&tracked=true")
        self.assertEqual([r["term"] for r in tracked_ranks["rows"]], ["sif only term"])
        self.assertTrue(tracked_ranks["rows"][0]["tracked"]["is_tracked"])
        self.assertEqual(tracked_ranks["rows"][0]["tracked"]["note"], "仅 SIF 跟踪")
        self.assertFalse(tracked_ranks["rows"][0]["inservice"]["active"])
        self.assertEqual(tracked_ranks["rows"][0]["inservice"]["reason"], "not_appeared")
        tracked_kw = self.get_json(f"/api/v1/keywords?scope_id={scope_id}&day=2027-01-03&tracked=true")
        self.assertEqual([r["term"] for r in tracked_kw["rows"]], ["sif only term"])
        self.assertTrue(tracked_kw["rows"][0]["ads"]["clicks"]["value"] is None)
        ov = self.get_json(f"/api/v1/overview?scope_id={scope_id}&day=2027-01-03&compare_day=2027-01-02")
        self.assertEqual((ov["tracked_rank_moves"]["improved"], ov["tracked_rank_moves"]["total"]), (1, 1))
        # 标签/备注更新与停用持久化（接口层；刷新持久化由浏览器用例验证）
        S.put_tracked(self.server.port, self.server.token, scope_id=scope_id, term="sif only term",
                      label="SIF ONLY TERM", note="更新备注", enabled=False)
        list_tr = self.get_json(f"/api/v1/tracked?scope_id={scope_id}&include_disabled=true")
        item = [x for x in list_tr["items"] if x["term"] == "sif only term"][0]
        self.assertFalse(item["enabled"])
        self.assertEqual(item["note"], "更新备注")
        self.assertEqual(item["label"], "SIF ONLY TERM")
        ranks_after_disable = self.get_json(f"/api/v1/ranks?scope_id={scope_id}&day=2027-01-03&tracked=true")
        self.assertEqual(ranks_after_disable["total"], 1)  # is_tracked true 即使停用仍标记为已重点词？见下断言
        # 启用状态语义：停用后仍显示重点标记（已停用），但 overview 升降只统计已启用重点词
        ov2 = self.get_json(f"/api/v1/overview?scope_id={scope_id}&day=2027-01-03&compare_day=2027-01-02")
        self.assertEqual(ov2["tracked_rank_moves"]["total"], 0)

        # 自动定向 / 商品定向独立，不分配给同名词
        res_auto = self.import_file("ads_auto_2027-01-04.xlsx", xlsx_bytes(B.auto_targeting_ads_sheets()),
                                    kind="ads", key=key("auto"))
        self.assertTrue(res_auto["batch_id"])
        kw_auto_day = self.get_json(f"/api/v1/keywords?scope_id={scope_id}&day=2027-01-04&entity=keyword")
        self.assertEqual({r["term"] for r in kw_auto_day["rows"]}, {"demo term"})
        demo_auto = rows_by_term(kw_auto_day)["demo term"]
        self.assertEqual(demo_auto["ads"]["impressions"]["value"], 1000)
        self.assertEqual(demo_auto["ads"]["clicks"]["value"], 20)
        self.assertEqual(demo_auto["ads"]["spend_u"]["value"], 10_000_000)
        self.assertEqual(demo_auto["ads"]["orders"]["value"], 2)
        # 同一批里商品定向表达式/名称也含 demo term，但不得并入 keywords entity=keyword
        auto = self.get_json(f"/api/v1/keywords?scope_id={scope_id}&day=2027-01-04&entity=auto")
        self.assertEqual(auto["total"], 1)
        self.assertEqual(auto["rows"][0]["term"], "close-match")
        self.assertEqual(auto["rows"][0]["ads"]["impressions"]["value"], 200)
        self.assertEqual(auto["rows"][0]["ads"]["clicks"]["value"], 2)
        self.assertEqual(auto["rows"][0]["ads"]["spend_u"]["value"], 1_000_000)
        self.assertIsNone(auto["rows"][0]["rank"])
        self.assertIsNone(auto["rows"][0]["tracked"])
        self.assertIsNone(auto["rows"][0]["inservice"])
        self.assertEqual(auto["meta"]["entity"], "auto")
        targeting = self.get_json(f"/api/v1/keywords?scope_id={scope_id}&day=2027-01-04&entity=targeting")
        self.assertEqual(targeting["total"], 2)
        tg_terms = {r["term"]: r for r in targeting["rows"]}
        self.assertIn("demo term", tg_terms)  # 商品定向同名表达式独立保留
        self.assertEqual(tg_terms["demo term"]["ads"]["impressions"]["value"], 80)
        self.assertEqual(tg_terms["demo term"]["ads"]["spend_u"]["value"], 2_000_000)
        self.assertIsNone(tg_terms["demo term"]["rank"])
        self.assertIsNone(tg_terms["demo term"]["inservice"])
        self.assertEqual(targeting["meta"]["entity"], "targeting")
        # 切回 entity=keyword 的 demo term 仍只有关键词行指标（未被定向污染）
        kw_auto_day2 = self.get_json(f"/api/v1/keywords?scope_id={scope_id}&day=2027-01-04&entity=keyword")
        self.assertEqual(rows_by_term(kw_auto_day2)["demo term"]["ads"]["impressions"]["value"], 1000)

        # 切换日期：无广告单日快照的 SIF 日（2026-12-30）仍可看自然位，广告指标为空
        kw_sif_day = self.get_json(f"/api/v1/keywords?scope_id={scope_id}&day=2026-12-30")
        self.assertEqual({r["term"] for r in kw_sif_day["rows"]}, {"demo term", "sif only term", "variant term"})
        demo_30 = rows_by_term(kw_sif_day)["demo term"]
        self.assertEqual(demo_30["rank"]["position"], 32)
        self.assertIsNone(demo_30["ads"]["clicks"]["value"])
        self.assertEqual(demo_30["ads"]["clicks"]["na_reason"], "no_data")
        self.assertFalse(demo_30["inservice"]["active"])
        self.assertEqual(demo_30["inservice"]["reason"], "no_daily_report")
        self.assertIn("ADS_WINDOW_UNAVAILABLE", [w["code"] for w in kw_sif_day["meta"]["warnings"]])

        # 切换产品：同文件映射到 DEMO02 独立范围，DEMO01 数据不受影响
        pv_map = self.preview_ready("ads_S1.xlsx", F.ads_s1_xlsx(), kind="ads")
        patched = self.api("PATCH", f"/api/v1/previews/{pv_map['preview_id']}",
                           body={"revision": pv_map["revision"], "product_mapping": {"DEMO01": "DEMO02"}})
        self.assertEqual(patched.status, 200, patched.text)
        pv_map2 = patched.json()
        self.assertEqual([p["product_code"] for p in pv_map2["products"]], ["DEMO02"])
        self.assertTrue(pv_map2["can_confirm"], pv_map2.get("errors"))
        self.assertFalse(pv_map2["duplicate"]["is_duplicate_file"])
        job_map = self.confirm(pv_map["preview_id"], pv_map2["revision"], key=key("map-demo02"))
        self.assertTrue(job_map["result_id"])
        scopes = self.list_scopes()
        self.assertEqual({(s["product"], s["store"], s["market"]) for s in scopes},
                         {("DEMO01", "DEMO", "US"), ("DEMO02", "DEMO", "US")})
        s1 = self.scope("DEMO01")
        s2 = self.scope("DEMO02")
        self.assertNotEqual(s1["scope_id"], s2["scope_id"])
        ov1 = self.get_json(f"/api/v1/overview?scope_id={s1['scope_id']}&day=2027-01-03&window_days=1")
        ov2 = self.get_json(f"/api/v1/overview?scope_id={s2['scope_id']}&day=2027-01-03&window_days=1")
        self.assertEqual(ov1["scope"]["product"], "DEMO01")
        self.assertEqual(ov2["scope"]["product"], "DEMO02")
        self.assertEqual(ov2["totals"]["clicks"]["value"], 30)
        self.assertEqual(ov2["totals"]["spend_u"]["value"], 18_000_000)
        kw_demo2 = self.get_json(f"/api/v1/keywords?scope_id={s2['scope_id']}&day=2027-01-03")
        self.assertEqual(kw_demo2["total"], 1)
        self.assertEqual(rows_by_term(kw_demo2)["demo term"]["ads"]["clicks"]["value"], 30)
        # DEMO02 无 SIF，SIF-only 口径不影响 DEMO01
        self.assertIsNone(s2["latest_sif_day"])
        self.assertEqual(s1["latest_sif_day"], "2027-01-03")

    def test_T08_inservice_daily_states_and_window_only(self):
        self.seed_full()  # S1 2027-01-03 + SIF history
        scope_id = self.scope("DEMO01")["scope_id"]
        # 2027-01-05 单日广告：已启用 / 已暂停 / 状态为空 / 多活动 / 一启用一暂停
        self.import_file("ads_inservice_2027-01-05.xlsx", xlsx_bytes(B.inservice_ads_sheets()),
                         kind="ads", key=key("insvc"))
        kw = self.get_json(f"/api/v1/keywords?scope_id={scope_id}&day=2027-01-05")
        rows = rows_by_term(kw)
        self.assertEqual(set(rows), {"paused term", "state blank term", "active term", "multi two term", "one paused one active"})
        # 已暂停 → 不在投 paused
        self.assertFalse(rows["paused term"]["inservice"]["active"])
        self.assertEqual(rows["paused term"]["inservice"]["reason"], "paused")
        # 出现但状态为空 → 不在投 state_unknown
        self.assertFalse(rows["state blank term"]["inservice"]["active"])
        self.assertEqual(rows["state blank term"]["inservice"]["reason"], "state_unknown")
        # 已启用 → 在投 active
        self.assertTrue(rows["active term"]["inservice"]["active"])
        self.assertEqual(rows["active term"]["inservice"]["reason"], "active")
        self.assertEqual(rows["active term"]["inservice"]["campaign_ids"], ["C5"])
        self.assertEqual(rows["active term"]["inservice"]["campaign_count"], 1)
        self.assertFalse(rows["active term"]["inservice"]["multi_campaign"])
        # 同词两个活动均启用 → 多活动悬停提示固定文案
        multi = rows["multi two term"]["inservice"]
        self.assertTrue(multi["active"])
        self.assertEqual(multi["campaign_ids"], ["C6", "C7"])
        self.assertEqual(multi["campaign_count"], 2)
        self.assertTrue(multi["multi_campaign"])
        self.assertEqual(multi["hover_note"], "在多个广告活动中")
        self.assertEqual({c["campaign_id"] for c in multi["campaigns"]}, {"C6", "C7"})
        # 一行启用一行暂停：active，多活动只按参与判定的已启用行去重
        mixed = rows["one paused one active"]["inservice"]
        self.assertTrue(mixed["active"])
        self.assertEqual(mixed["campaign_ids"], ["C6"])
        self.assertEqual(mixed["campaign_count"], 1)
        self.assertFalse(mixed["multi_campaign"])
        self.assertIsNone(mixed["hover_note"])

        # 引入 7 日窗口（覆盖 12-28~01-03）与 SIF 01-04
        pv7 = self.preview_ready(F.ADS_WINDOW_7D_NAME, xlsx_bytes(F.ads_window_7d_sheets()), kind="ads")
        self.assertTrue(pv7["day_range"]["needs_confirm"])
        patched = self.api("PATCH", f"/api/v1/previews/{pv7['preview_id']}",
                           body={"revision": pv7["revision"], "confirm_year": 2027})
        self.assertEqual(patched.status, 200, patched.text)
        pv7b = patched.json()
        self.assertTrue(pv7b["can_confirm"], pv7b.get("errors"))
        self.confirm(pv7["preview_id"], pv7b["revision"], key=key("insvc-7d"))
        self.import_file("sif_2027-01-04.xlsx", xlsx_bytes(F.sif_day_0104_sheets()), kind="sif", key=key("insvc-sif0104"))

        # 当天没有单日广告报表（且在 7 日窗口范围内）→ 不在投，原因 no_daily_report_window_only
        kw_0101 = self.get_json(f"/api/v1/keywords?scope_id={scope_id}&day=2027-01-01")
        demo_0101 = rows_by_term(kw_0101)["demo term"]
        self.assertEqual(demo_0101["rank"]["position"], None)
        self.assertEqual(demo_0101["rank"]["status"], "not_indexed")
        self.assertFalse(demo_0101["inservice"]["active"])
        self.assertEqual(demo_0101["inservice"]["reason"], "no_daily_report_window_only")
        # 多日窗口里的 demo term 启用行不得被当作当天在投
        rk_0101 = rows_by_term(self.get_json(f"/api/v1/ranks?scope_id={scope_id}&day=2027-01-01"))["demo term"]
        self.assertFalse(rk_0101["inservice"]["active"])
        self.assertEqual(rk_0101["inservice"]["reason"], "no_daily_report_window_only")

        # 当天完全没有报表（01-04 不在 7 日窗口内且无单日广告）→ 不在投 no_daily_report
        kw_0104 = self.get_json(f"/api/v1/keywords?scope_id={scope_id}&day=2027-01-04")
        demo_0104 = rows_by_term(kw_0104)["demo term"]
        self.assertFalse(demo_0104["inservice"]["active"])
        self.assertEqual(demo_0104["inservice"]["reason"], "no_daily_report")
        self.assertEqual(demo_0104["rank"]["position"], 17)

        # 有单日报表但词未出现 → not_appeared（sif only term on 01-03）
        kw_0103 = self.get_json(f"/api/v1/keywords?scope_id={scope_id}&day=2027-01-03")
        sif_only = rows_by_term(kw_0103)["sif only term"]
        self.assertFalse(sif_only["inservice"]["active"])
        self.assertEqual(sif_only["inservice"]["reason"], "not_appeared")
        # 详情逐日历史同样逐日计算，不沿用前一天
        det = self.get_json(f"/api/v1/keywords/detail?scope_id={scope_id}&term=demo+term&day=2027-01-03")
        hist = {h["day"]: h for h in det["inservice"]["history"]}
        self.assertEqual(len(hist), 7)
        self.assertTrue(hist["2027-01-03"]["active"])
        self.assertFalse(hist["2027-01-02"]["active"])
        # 01-02 / 12-31 仅被 7 日窗口覆盖、没有单日广告报表 → 不在投，原因窗口-only
        self.assertEqual(hist["2027-01-02"]["reason"], "no_daily_report_window_only")
        self.assertFalse(hist["2026-12-31"]["active"])
        self.assertEqual(hist["2026-12-31"]["reason"], "no_daily_report_window_only")

    def test_empty_and_single_side_states_api(self):
        # ---- 空库 ----
        health = self.get_json("/api/v1/health")
        self.assertEqual(health["status"], "ok")
        self.assertTrue(health["db_initialized"])
        self.assertEqual(self.list_scopes(), [])
        self.assertEqual(self.list_batches()["total"], 0)
        no_scope = self.api("GET", "/api/v1/overview")
        self.assertEqual(no_scope.status, 400)
        self.assertEqual(no_scope.json()["error"]["code"], "SCOPE_REQUIRED")
        uk = self.api("GET", "/api/v1/overview?scope_id=S_NOPE")
        self.assertEqual(uk.status, 404)
        self.assertEqual(uk.json()["error"]["code"], "SCOPE_NOT_FOUND")
        self.assertEqual(self.api("GET", "/api/v1/keywords?scope_id=S_NOPE").status, 404)
        self.assertEqual(self.api("GET", "/api/v1/ranks?scope_id=S_NOPE").status, 404)
        self.assertEqual(self.api("GET", "/api/v1/tracked?scope_id=S_NOPE").status, 404)
        # 空库手动备份可用（数据库/配置/清单），warning 说明最小备份不含原件并提示恢复功能
        bk = self.api("POST", "/api/v1/backups", body={"note": "空库验收"})
        self.assertEqual(bk.status, 201, bk.text)
        payload = bk.json()
        self.assertEqual(payload["includes"], ["db", "config"])
        self.assertFalse(payload["sources_included"])
        self.assertIn("恢复功能", payload["warning"])
        self.assertNotIn("第三阶段", payload["warning"])
        self.assertTrue((self.config.backups_dir / payload["file_name"]).is_file())
        listing = self.get_json("/api/v1/backups")
        self.assertEqual(listing["total"], 1)
        self.assertTrue(listing["items"][0]["valid"])

        # ---- 仅广告（无 SIF）：可独立复盘，自然位空数据有原因，不显示 0 ----
        scope_id = self.seed_s1()
        scopes = self.list_scopes()
        self.assertEqual(len(scopes), 1)
        self.assertEqual(scopes[0]["latest_ad_day"], "2027-01-03")
        self.assertIsNone(scopes[0]["latest_sif_day"])
        self.assertEqual(scopes[0]["sif_days"], [])
        ov = self.get_json(f"/api/v1/overview?scope_id={scope_id}")
        self.assertEqual(ov["day"], "2027-01-03")
        self.assertEqual(ov["totals"]["clicks"]["value"], 30)
        self.assertEqual(ov["coverage"]["ad_days_available"], 1)
        self.assertEqual(ov["coverage"]["sif_days_available"], 0)
        self.assertEqual(len(ov["coverage"]["missing_days"]), 7)
        self.assertIn("SIF_DAY_UNAVAILABLE", [w["code"] for w in ov["warnings"]])
        self.assertEqual(ov["tracked_rank_moves"]["total"], 0)
        self.assertFalse(ov["tracked_rank_moves"]["compare_day_available"])
        # 关键词 360 仅广告词：自然位空，在投仍判定
        kw = self.get_json(f"/api/v1/keywords?scope_id={scope_id}&day=2027-01-03")
        self.assertEqual({r["term"] for r in kw["rows"]}, {"demo term"})
        demo = rows_by_term(kw)["demo term"]
        self.assertEqual(demo["ads"]["clicks"]["value"], 30)
        self.assertIsNone(demo["rank"]["position"])
        self.assertEqual(demo["rank"]["status"], "no_daily_sif")
        self.assertEqual(demo["rank"]["no_data_reason"], "no_daily_sif")
        self.assertTrue(demo["inservice"]["active"])
        self.assertTrue(demo["inservice"]["multi_campaign"])
        self.assertIn("SIF_DAY_UNAVAILABLE", [w["code"] for w in kw["meta"]["warnings"]])
        # 详情：自然位每日 no_daily_sif / 无有效名次，7 天统计为空+原因
        det = self.get_json(f"/api/v1/keywords/detail?scope_id={scope_id}&term=demo+term&day=2027-01-03")
        self.assertEqual(len(det["ads"]["breakdown"]), 2)
        self.assertTrue(all(d["status"] in ("no_daily_sif", "no_data") for d in det["ranks"]["by_day"]))
        self.assertEqual(det["ranks"]["seven_day"]["ranked_days"], 0)
        self.assertEqual(det["ranks"]["seven_day"]["collected_days"], 0)
        self.assertIsNone(det["ranks"]["seven_day"]["best"])
        self.assertIsNone(det["ranks"]["seven_day"]["avg"])
        self.assertIsNotNone(det["ranks"]["seven_day"].get("na_reason"))
        # 自然位列表：无 SIF 快照时给出覆盖为空，不伪装有名次
        rk = self.get_json(f"/api/v1/ranks?scope_id={scope_id}&day=2027-01-03")
        self.assertFalse(rk["coverage"]["sif_day_available"])
        self.assertEqual(rk["total"], 0)
        # 添加重点词（无 SIF 仍可追踪）：行保留为当天无 SIF 采集、不在投
        S.put_tracked(self.server.port, self.server.token, scope_id=scope_id, term="demo term", note="仅广告")
        rk2 = self.get_json(f"/api/v1/ranks?scope_id={scope_id}&day=2027-01-03")
        self.assertEqual(rk2["total"], 1)
        row = rk2["rows"][0]
        self.assertEqual(row["position_status"], "no_daily_sif")
        self.assertIsNone(row["position"])
        self.assertTrue(row["tracked"]["is_tracked"])
        self.assertTrue(row["inservice"]["active"])
        self.assertEqual(row["inservice"]["hover_note"], "在多个广告活动中")

    def test_only_sif_scope_queries(self):
        # 仅 SIF（无广告）的独立范围
        self.seed_sif_history()
        scope = self.scope("DEMO01")
        scope_id = scope["scope_id"]
        self.assertIsNone(scope["latest_ad_day"])
        self.assertEqual(scope["latest_sif_day"], "2027-01-03")
        self.assertEqual(scope["ad_windows"], [])
        self.assertEqual(scope["sif_days"], F.SIF_HISTORY_DAYS)
        # 关键词 360：广告指标为空 + 原因，不在投（当天无广告报表），自然位与 7 天统计正常
        kw = self.get_json(f"/api/v1/keywords?scope_id={scope_id}&day=2027-01-03")
        self.assertEqual({r["term"] for r in kw["rows"]}, {"demo term", "sif only term", "variant term"})
        demo = rows_by_term(kw)["demo term"]
        self.assertEqual(demo["rank"]["position"], 18)
        self.assertEqual(demo["rank"]["seven_day"]["avg"], 30.8)
        self.assertIsNone(demo["ads"]["clicks"]["value"])
        self.assertEqual(demo["ads"]["clicks"]["na_reason"], "no_data")
        self.assertFalse(demo["inservice"]["active"])
        self.assertEqual(demo["inservice"]["reason"], "no_daily_report")
        self.assertIn("ADS_WINDOW_UNAVAILABLE", [w["code"] for w in kw["meta"]["warnings"]])
        # 自然位追踪：SIF 正常追踪，在投显示不在投/无广告报表
        rk = self.get_json(f"/api/v1/ranks?scope_id={scope_id}&day=2027-01-03")
        self.assertEqual(rk["total"], 3)
        rdemo = rows_by_term(rk)["demo term"]
        self.assertEqual(rdemo["position"], 18)
        self.assertEqual((rdemo["seven_day"]["best"], rdemo["seven_day"]["worst"]), (18, 43))
        self.assertFalse(rdemo["inservice"]["active"])
        self.assertEqual(rdemo["inservice"]["reason"], "no_daily_report")
        # 重点词升降数可直接基于 SIF 计算（不需要广告）
        S.put_tracked(self.server.port, self.server.token, scope_id=scope_id, term="demo term", note="仅SIF")
        moved = self.get_json(f"/api/v1/ranks?scope_id={scope_id}&day=2027-01-03&tracked=true")
        self.assertEqual([r["term"] for r in moved["rows"]], ["demo term"])
        # 详情：广告每日无快照、自然位区分 no_daily_sif 与 not_indexed
        det = self.get_json(f"/api/v1/keywords/detail?scope_id={scope_id}&term=demo+term&day=2027-01-03")
        self.assertTrue(all(d.get("has_snapshot") is False for d in det["ads"]["by_day"]))
        by_day = {d["day"]: d for d in det["ranks"]["by_day"]}
        self.assertEqual(by_day["2026-12-31"]["status"], "no_daily_sif")
        self.assertFalse(by_day["2026-12-31"]["has_data"])
        self.assertEqual(by_day["2027-01-01"]["status"], "not_indexed")
        self.assertTrue(by_day["2027-01-01"]["has_data"])
        self.assertIsNone(by_day["2027-01-01"]["position"])

    def test_contract_sif_only_overview(self):
        """契约 03 §4：无广告时 totals 为空原因对象、tracked_rank_moves 仍可基于 SIF 计算。

        当前实现（aoas_ads/queries/overview.py）在仅有 SIF 的范围/日期返回 422 window_unavailable。
        本用例按契约断言；若失败即为独立验收缺陷（D-01）。
        """
        self.seed_sif_history()
        scope = self.scope("DEMO01")
        scope_id = scope["scope_id"]
        S.put_tracked(self.server.port, self.server.token, scope_id=scope_id, term="demo term", note="仅SIF")
        resp = self.api("GET", f"/api/v1/overview?scope_id={scope_id}&day=2027-01-03")
        self.assertEqual(
            resp.status, 200,
            f"仅 SIF 无广告时 overview 应返回 200 + 空广告原因（契约 03 §4），实际 {resp.status}: {resp.text[:300]}",
        )
        ov = resp.json()
        # 无广告契约字段（D-01a 修复）：
        self.assertEqual(ov["ads"], {"available": False, "reason": "no_data", "window": None})
        self.assertEqual(ov["layer"], "none")
        self.assertIsNone(ov["window"])
        self.assertEqual(ov["day"], "2027-01-03")
        for metric in ("clicks", "impressions", "spend_u", "sales_u", "orders", "ctr", "cvr", "cpc_u", "acos", "roas"):
            self.assertEqual(ov["totals"][metric], {"value": None, "na_reason": "no_data"}, metric)
        self.assertIn("NO_ADS_DATA", [w["code"] for w in ov["warnings"]])
        self.assertEqual(ov["tracked_rank_moves"]["total"], 1)
        self.assertEqual(ov["tracked_rank_moves"]["improved"], 1)
        self.assertEqual(ov["tracked_rank_moves"]["day"], "2027-01-03")
        self.assertEqual(ov["tracked_rank_moves"]["compare_day"], "2027-01-02")
        # 保留 SIF 覆盖/趋势/可用日期，不因无广告丢弃
        self.assertEqual(ov["coverage"]["ad_days_available"], 0)
        self.assertEqual(ov["coverage"]["sif_days_available"], 6)
        self.assertIn("2026-12-31", ov["coverage"]["missing_days"])
        self.assertEqual(ov["available"]["windows"], [])
        self.assertIn("2027-01-03", ov["available"]["days"])
        self.assertEqual(ov["trend"]["x"][-1], "2027-01-03")
        self.assertEqual(ov["trend"]["tracked_moves"]["improved"]["values"][-1], 1)
        self.assertTrue(all(v is None for v in ov["trend"]["ad_metrics"]["clicks"]["values"]))
        # 有广告但缺指定窗口仍为 422（在 T03 已覆盖，这里再直接核对一次）
        self.seed_s1()
        bad = self.api("GET", f"/api/v1/overview?scope_id={scope_id}&day=2027-01-03&window_days=7")
        self.assertEqual(bad.status, 422)
        self.assertEqual(bad.json()["error"]["code"], "window_unavailable")


if __name__ == "__main__":
    unittest.main(verbosity=2)

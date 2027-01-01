# -*- coding: utf-8 -*-
"""T6 第二阶段测试：规则边界、旧配置导入、版本发布与试算（T09 / T11 规则部分）。

运行（无需 pytest）::

    python tests/v4/test_rules.py
"""

from __future__ import annotations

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

from conftest import multipart_body  # noqa: E402
from fixtures import imports_fixtures as F  # noqa: E402
from fixtures import zhichi_fixtures as Z  # noqa: E402
from fixtures.generator import xlsx_bytes  # noqa: E402
from test_imports import ImportApiTestCase  # noqa: E402
from aoas_ads.rules import constants as RC  # noqa: E402
from aoas_ads.rules import engine as rule_engine  # noqa: E402

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _row(
    *,
    entity="关键词",
    campaign_id="C1",
    group_id="G1",
    target_id="00101",
    state="已启用",
    bid_u=1_000_000,
    impressions=1000,
    clicks=20,
    spend_u=10_000_000,
    sales_u=40_000_000,
    orders=2,
    term="demo term",
    match_type="精准",
    raw_term=None,
    src_row=1,
    row_id="R0001",
):
    return {
        "id": row_id,
        "snap": "P0001",
        "src_row": src_row,
        "entity": entity,
        "campaign_id": campaign_id,
        "campaign_name": "C1",
        "group_id": group_id,
        "group_name": "G1",
        "target_id": target_id,
        "target_name": raw_term or term,
        "sku": None,
        "sku_list_json": None,
        "asin": None,
        "raw_term": raw_term if raw_term is not None else term,
        "term": term,
        "match_type": match_type,
        "target_kind": None,
        "state": state,
        "bid_u": bid_u,
        "impressions": impressions,
        "clicks": clicks,
        "spend_u": spend_u,
        "sales_u": sales_u,
        "orders": orders,
        "raw_json": "{}",
    }


class TestRuleBoundariesUnit(unittest.TestCase):
    """规则动作/实体/指标边界与求值口径（不依赖 HTTP/DB）。"""

    def test_action_entity_metric_whitelist_and_unsupported(self):
        # 合法规则
        result = rule_engine.normalize_rules(
            [
                {"id": "p1", "entities": ["关键词"], "action": "暂停", "conditions": [{"field": "点击量", "op": ">", "value": 15}]},
                {"id": "p2", "entities": ["商品定向"], "action": "降低竞价", "bid_delta": {"type": "percent", "value": 0.1}, "conditions": [{"field": "ACOS", "op": ">", "value": "30%"}]},
                {"id": "p3", "entities": ["广告活动", "广告组"], "action": "暂停", "conditions": [{"field": "花费", "op": ">", "value": 50}]},
                {"id": "b1", "entities": ["关键词", "商品定向"], "action": "提高竞价", "bid_delta": {"type": "amount", "value": 0.1}, "conditions": [{"field": "CPC", "op": "<", "value": 0.3}]},
                {"id": "o1", "action": "观察", "scope": "自然位", "rank_condition": {"op": "<=", "position": 20}},
            ],
            strict=True,
        )
        self.assertEqual(len(result["rules"]), 5)
        self.assertEqual(result["unsupported"], [])
        rules = {r["id"]: r for r in result["rules"]}
        self.assertEqual(rules["p2"]["conditions"][0]["value"], 0.3)  # 30% -> 0.30
        self.assertEqual(rules["b1"]["bid_delta"], {"type": "amount", "value": 0.1})
        self.assertEqual(rules["o1"]["scope"], "natural")
        # 仅观察规则不能带上传动作
        bad_natural = rule_engine.normalize_rules(
            [{"id": "o2", "action": "暂停", "scope": "自然位", "rank_condition": {"op": "<=", "position": 5}}], strict=True
        )
        self.assertEqual(len(bad_natural["rules"]), 0)
        self.assertEqual(len(bad_natural["unsupported"]), 1)
        self.assertIn("自然位规则仅允许观察", bad_natural["unsupported"][0]["reason"])

        # 首期不支持：动作/层级/派生字段
        unsupported_raw = [
            {"id": "u1", "entities": ["关键词"], "action": "优化Listing", "conditions": [{"field": "展示量", "op": ">", "value": 5000}]},
            {"id": "u2", "entities": ["关键词"], "action": "检查详情页", "conditions": [{"field": "点击量", "op": ">", "value": 50}]},
            {"id": "u3", "entities": ["商品广告"], "action": "暂停", "conditions": [{"field": "点击量", "op": ">", "value": 8}]},
            {"id": "u4", "entities": ["广告活动"], "action": "降低竞价", "bid_delta": {"type": "percent", "value": 0.1}, "conditions": [{"field": "点击量", "op": ">", "value": 8}]},
            {"id": "u5", "entities": ["广告组"], "action": "提高竞价", "bid_delta": {"type": "percent", "value": 0.1}, "conditions": [{"field": "点击量", "op": ">", "value": 8}]},
            {"id": "u6", "entities": ["关键词"], "action": "降低竞价", "bid_delta": {"type": "percent", "value": 0.1}, "conditions": [{"field": "产品阶段", "op": "=", "value": "新品期"}]},
            {"id": "u7", "entities": ["关键词"], "action": "降低竞价", "bid_delta": {"type": "percent", "value": 0.1}, "conditions": [{"field": "销售额", "op": "<", "value": 10}]},
            {"id": "u8", "entities": ["关键词"], "action": "降低竞价", "bid_delta": {"type": "percent", "value": 0.1}, "conditions": [{"field": "ROAS", "op": "<", "value": 2}]},
        ]
        res = rule_engine.normalize_rules(unsupported_raw, strict=False)
        self.assertEqual(len(res["rules"]), 0)
        self.assertEqual(len(res["unsupported"]), len(unsupported_raw))
        reasons = {u["rule_id"]: u["reason"] for u in res["unsupported"]}
        self.assertIn("优化Listing", reasons["u1"])
        self.assertIn("检查详情页", reasons["u2"])
        self.assertIn("商品广告", reasons["u3"])
        self.assertIn("调价仅支持关键词/商品定向", reasons["u4"])
        self.assertIn("调价仅支持关键词/商品定向", reasons["u5"])
        self.assertIn("产品阶段", reasons["u6"])
        self.assertIn("销售额", reasons["u7"])
        self.assertIn("ROAS", reasons["u8"])

        # 旧配置「全部」展开为首期支持的关键词/商品定向（移除商品广告）
        all_rule = rule_engine.normalize_rules(
            [{"id": "all1", "entities": "全部", "action": "暂停", "conditions": [{"field": "点击量", "op": ">", "value": 1}]}], strict=True
        )
        self.assertEqual(all_rule["rules"][0]["entities"], ["关键词", "商品定向"])

        # 非法比较符/未知字段抛 RuleValidationError（strict）
        with self.assertRaises(rule_engine.RuleValidationError):
            rule_engine.normalize_rules(
                [{"id": "bad", "entities": ["关键词"], "action": "暂停", "conditions": [{"field": "点击量", "op": "≈", "value": 1}]}], strict=True
            )
        with self.assertRaises(rule_engine.RuleValidationError):
            rule_engine.normalize_rules(
                [{"id": "bad2", "entities": ["关键词"], "action": "暂停", "conditions": [{"field": "未知字段", "op": ">", "value": 1}]}], strict=True
            )

        # 旧 config 百分数阈值按旧口径除以 100
        legacy = rule_engine.normalize_rules(
            [
                {"id": "旧", "entities": "关键词/商品定向", "action": "降低竞价", "adj_percent": 30, "conditions": [
                    {"field": "点击量", "op": ">", "value": 15},
                    {"field": "ACOS", "op": ">", "value": 30, "logic": "且"},
                ]}
            ],
            strict=True,
            legacy_percent=True,
        )
        rule = legacy["rules"][0]
        self.assertEqual(rule["bid_delta"], {"type": "percent", "value": 0.3})
        self.assertEqual(rule["conditions"][1]["value"], 0.3)
        # old column letters AS=点击量 / AZ=ACOS
        letter_rule = rule_engine.normalize_rules(
            [{"id": "letter", "entities": "关键词", "action": "暂停", "conditions": [{"field": "AS", "op": ">", "value": 1}]}], strict=True
        )
        self.assertEqual(letter_rule["rules"][0]["conditions"][0]["field"], "clicks")

    def test_unknown_metric_not_hit_and_paused_protection(self):
        rule = rule_engine.normalize_rules(
            [
                {
                    "id": "R1",
                    "entities": ["关键词", "商品定向"],
                    "action": "降低竞价",
                    "bid_delta": {"type": "percent", "value": 0.1},
                    "conditions": [
                        {"field": "点击量", "op": ">=", "value": 10},
                        {"field": "ACOS", "op": ">", "value": 0.3},
                    ],
                }
            ],
            strict=True,
        )["rules"]
        # sales_u None -> ACOS 未知，不命中（不能按 0 处理）
        unknown_row = _row(sales_u=None, clicks=20, orders=2, bid_u=1_000_000)
        res = rule_engine.evaluate_rules(rule, [unknown_row])
        self.assertEqual(res["hits"], [])
        # 分母为 0：ACOS 未知（sales=0）
        zero_sales = _row(sales_u=0, clicks=20, orders=0, bid_u=1_000_000)
        self.assertEqual(rule_engine.evaluate_rules(rule, [zero_sales])["hits"], [])
        # 命中且 10% 降价 => 0.90
        hit_row = _row(sales_u=10_000_000, clicks=20, orders=2, bid_u=1_000_000)
        res2 = rule_engine.evaluate_rules(rule, [hit_row])
        self.assertEqual(len(res2["hits"]), 1)
        self.assertEqual(res2["hits"][0]["proposed"]["value"], 900_000)
        self.assertEqual(res2["hits"][0]["proposed"]["action"], RC.ACTION_LOWER)
        # 已暂停保护
        paused = _row(state="已暂停", sales_u=10_000_000, clicks=20, orders=2, bid_u=1_000_000)
        res3 = rule_engine.evaluate_rules(rule, [paused])
        self.assertEqual(res3["hits"], [])
        self.assertEqual(len(res3["protected"]), 1)
        # 商品广告/未知层级不参与动作
        product_ad = _row(entity="商品广告", sales_u=10_000_000, clicks=20, orders=2)
        self.assertEqual(rule_engine.evaluate_rules(rule, [product_ad])["hits"], [])

    def test_or_logic_and_shadowed_second_rule_and_observe_only(self):
        rules = rule_engine.normalize_rules(
            [
                {"id": "or_rule", "entities": ["关键词"], "action": "暂停", "logic": "or", "priority": 1, "conditions": [
                    {"field": "点击量", "op": ">", "value": 50},
                    {"field": "订单数", "op": "=", "value": 0},
                ]},
                {"id": "second", "entities": ["关键词"], "action": "降低竞价", "priority": 2, "bid_delta": {"type": "percent", "value": 0.1}, "conditions": [
                    {"field": "点击量", "op": ">=", "value": 10},
                ]},
                {"id": "obs", "action": "观察", "scope": "自然位", "rank_condition": {"op": "<=", "position": 20}},
            ],
            strict=True,
        )["rules"]
        row = _row(sales_u=None, clicks=20, orders=0, bid_u=1_000_000)
        res = rule_engine.evaluate_rules(rules, [row], rank_rows=[{"term": "demo term", "label": "demo term", "status": "ranked", "position": 18}])
        self.assertEqual(len(res["hits"]), 1)
        hit = res["hits"][0]
        self.assertEqual(hit["rule_id"], "or_rule")
        self.assertEqual(hit["action"], RC.ACTION_PAUSE)
        self.assertEqual(len(hit.get("other_hits") or []), 1)
        self.assertEqual(hit["other_hits"][0]["rule_id"], "second")
        # 自然观察仅观察，无上传动作
        self.assertEqual(len(res["observations"]), 1)
        self.assertEqual(res["observations"][0]["action"], RC.ACTION_OBSERVE)
        self.assertEqual(res["observations"][0]["term"], "demo term")
        # 所有命中都不产生 observe 动作候选
        self.assertTrue(all(h["action"] != RC.ACTION_OBSERVE for h in res["hits"]))


class RuleApiTestCase(ImportApiTestCase):
    def config_import(self, filename, data, fields=None, token=True):
        body, content_type = multipart_body(
            fields={k: str(v) for k, v in (fields or {}).items()},
            files={"file": (filename, data, XLSX_MIME)},
        )
        return self.api("POST", "/api/v1/config/import", body=body, headers={"Content-Type": content_type}, token=token)

    def scope_id(self):
        rows = self.db_query("SELECT id FROM scope WHERE product = 'DEMO01'")
        self.assertTrue(rows)
        return rows[0]["id"]

    def published_r1(self):
        """导入仅含 R1（点击>=10 降低 10%）的旧配置，启用并发布。返回 ruleset。"""
        resp = self.config_import("config.xlsx", Z.r1_only_config_xlsx(), {"owner": "common"})
        self.assertEqual(resp.status, 200, resp.text)
        rs = resp.json()
        self.assertFalse(rs["enabled"])
        self.assertEqual(rs["state"], "draft")
        patched = self.api("PATCH", f"/api/v1/rulesets/{rs['id']}", body={"enabled": True})
        self.assertEqual(patched.status, 200, patched.text)
        self.assertTrue(patched.json()["enabled"])
        self.assertFalse(self.settings_rules_enabled())
        pub = self.api("POST", f"/api/v1/rulesets/{rs['id']}/publish", body={})
        self.assertEqual(pub.status, 200, pub.text)
        out = pub.json()
        self.assertEqual(out["state"], "published")
        self.assertTrue(out["enabled"])
        self.assertTrue(self.settings_rules_enabled())
        return out

    def settings_rules_enabled(self):
        rows = self.db_query("SELECT value_json FROM settings WHERE key = 'rules.enabled'")
        if not rows:
            return False
        import json

        return bool(json.loads(rows[0]["value_json"]))


class TestT09ConfigImportPublishSimulate(RuleApiTestCase):
    def test_T09_import_legacy_config_r1_simulate_diff_and_no_publish(self):
        batch_id, _preview = self.import_ads("ads_S1.xlsx", F.ads_s1_xlsx(), "t6-ads-s1")
        scope_id = self.scope_id()

        # 导入旧配置：包含 R1 与首期不支持项（商品广告/优化Listing/检查详情页/派生字段/销售额）
        resp = self.config_import("config.xlsx", Z.legacy_config_xlsx(), {"owner": "common"})
        self.assertEqual(resp.status, 200, resp.text)
        result = resp.json()
        summary = result["import_summary"]
        self.assertEqual(summary["supported_rules"], 1)
        self.assertEqual(result["rules"][0]["id"], "R1")
        self.assertEqual(result["rules"][0]["action"], "lower_bid")
        self.assertEqual(result["rules"][0]["bid_delta"], {"type": "percent", "value": 0.1})
        self.assertEqual(result["rules"][0]["conditions"][0]["field"], "clicks")
        self.assertEqual(result["rules"][0]["conditions"][0]["value"], 10)
        unsupported_ids = {u["rule_id"]: u["reason"] for u in summary["unsupported"]}
        self.assertIn("规则4", unsupported_ids)
        self.assertIn("规则5", unsupported_ids)
        self.assertIn("规则6", unsupported_ids)
        self.assertIn("规则7", unsupported_ids)
        self.assertIn("规则8", unsupported_ids)
        self.assertIn("商品广告", unsupported_ids["规则4"])
        self.assertIn("优化Listing", unsupported_ids["规则5"])
        self.assertIn("检查详情页", unsupported_ids["规则6"])
        self.assertIn("产品阶段", unsupported_ids["规则7"])
        self.assertIn("销售额", unsupported_ids["规则8"])
        # 旧「设置」仅回传，不覆盖新默认（新默认分隔符段位仍为 4）
        self.assertEqual(result["legacy_settings"].get("产品代码段序号"), 2)
        settings = self.db_query("SELECT value_json FROM settings WHERE key LIKE 'product_code.%'")
        values = {r["value_json"] for r in settings}
        self.assertIn("4", values)
        # 默认关闭：未启用不用于导出
        self.assertFalse(result["enabled"])
        self.assertFalse(self.settings_rules_enabled())

        # 用户显式启用并发布
        patched = self.api("PATCH", f"/api/v1/rulesets/{result['id']}", body={"enabled": True})
        self.assertEqual(patched.status, 200, patched.text)
        pub = self.api("POST", f"/api/v1/rulesets/{result['id']}/publish", body={})
        self.assertEqual(pub.status, 200, pub.text)
        published = pub.json()
        self.assertEqual(published["state"], "published")
        self.assertTrue(published["enabled"])
        self.assertTrue(self.settings_rules_enabled())

        # 草稿新版本：门槛改为 >=15
        draft_resp = self.api(
            "POST",
            "/api/v1/rulesets",
            body={
                "owner": "common",
                "name": "R1 门槛>=15",
                "enabled": True,
                "rules": [
                    {
                        "id": "R1",
                        "name": "点击量>=15 降低10%",
                        "entities": ["关键词", "商品定向"],
                        "action": "降低竞价",
                        "bid_delta": {"type": "percent", "value": 0.1},
                        "conditions": [{"field": "点击量", "op": ">=", "value": 15}],
                    }
                ],
            },
        )
        self.assertEqual(draft_resp.status, 200, draft_resp.text)
        draft = draft_resp.json()
        self.assertEqual(draft["state"], "draft")
        self.assertEqual(draft["ver"], published["ver"] + 1)

        sim = self.api("POST", f"/api/v1/rulesets/{draft['id']}/simulate", body={"scope_id": scope_id})
        self.assertEqual(sim.status, 200, sim.text)
        data = sim.json()
        # 原版命中 2 行（00101、00102），新版 1 行；消失 A2（00102）
        self.assertEqual(data["base_ruleset"]["id"], published["id"])
        self.assertEqual(data["summary"]["base_hits"], 2)
        self.assertEqual(data["summary"]["draft_hits"], 1)
        self.assertEqual(data["summary"]["added"], 0)
        self.assertEqual(data["summary"]["removed"], 1)
        self.assertEqual(data["summary"]["action_changed"], 0)
        self.assertEqual(len(data["removed"]), 1)
        self.assertEqual(data["removed"][0]["target_id"], "00102")
        self.assertEqual(len(data["draft"]["hits"]), 1)
        hit = data["draft"]["hits"][0]
        self.assertEqual(hit["target_id"], "00101")
        self.assertEqual(hit["proposed"]["value"], 900_000)
        # 条件实测值可查看
        cond = hit["conditions"][0]
        self.assertEqual(cond["field"], "clicks")
        self.assertEqual(cond["actual"], 20.0)
        self.assertEqual(cond["result"], "true")
        self.assertEqual(hit["metrics"]["clicks"], 20.0)
        # 试算只读：不发布草稿、不改已发布版本、不写导出记录
        still_draft = self.api("GET", f"/api/v1/rulesets/{draft['id']}").json()
        self.assertEqual(still_draft["state"], "draft")
        still_pub = self.api("GET", f"/api/v1/rulesets/{published['id']}").json()
        self.assertEqual(still_pub["state"], "published")
        self.assertEqual(still_pub["rules"][0]["conditions"][0]["value"], 10)
        self.assertEqual(self.db_query("SELECT COUNT(*) AS c FROM export_run")[0]["c"], 0)
        self.assertEqual(self.db_query("SELECT COUNT(*) AS c FROM review")[0]["c"], 0)

        # 取消/放弃草稿不影响已发布版本；发布新版本会归档旧版本
        pub2 = self.api("POST", f"/api/v1/rulesets/{draft['id']}/publish", body={})
        self.assertEqual(pub2.status, 200, pub2.text)
        self.assertEqual(pub2.json()["state"], "published")
        old = self.api("GET", f"/api/v1/rulesets/{published['id']}").json()
        self.assertEqual(old["state"], "archived")
        # 归档版本不可直接编辑
        imm = self.api("PATCH", f"/api/v1/rulesets/{published['id']}", body={"name": "x"})
        self.assertEqual(imm.status, 409)

    def test_T09_paused_protected_and_natural_observe_only(self):
        self.import_ads("ads_S1_paused.xlsx", xlsx_bytes(Z.ads_paused_sheets()), "t6-ads-paused")
        self.import_sif("sif_history_7d.xlsx", xlsx_bytes(F.sif_history_sheets()), "t6-sif-hist")
        scope_id = self.scope_id()

        # 导入旧配置 R1 并发布启用
        self.published_r1()

        # 新建含自然位观察规则的草稿并发布（仅观察）
        resp = self.api(
            "POST",
            "/api/v1/rulesets",
            body={
                "owner": "common",
                "name": "R1 + 自然位观察",
                "enabled": True,
                "rules": [
                    {
                        "id": "R1",
                        "entities": ["关键词", "商品定向"],
                        "action": "降低竞价",
                        "bid_delta": {"type": "percent", "value": 0.1},
                        "conditions": [{"field": "点击量", "op": ">=", "value": 10}],
                    },
                    {
                        "id": "OBS1",
                        "name": "自然排名<=20 观察",
                        "action": "观察",
                        "scope": "自然位",
                        "rank_condition": {"op": "<=", "position": 20},
                    },
                ],
            },
        )
        self.assertEqual(resp.status, 200, resp.text)
        draft = resp.json()
        pub = self.api("POST", f"/api/v1/rulesets/{draft['id']}/publish", body={})
        self.assertEqual(pub.status, 200, pub.text)

        sim = self.api("POST", f"/api/v1/rulesets/{draft['id']}/simulate", body={"scope_id": scope_id})
        self.assertEqual(sim.status, 200, sim.text)
        data = sim.json()
        # 已暂停关键词 00103 受保护，不命中
        self.assertEqual(data["summary"]["draft_hits"], 2)
        self.assertEqual({h["target_id"] for h in data["draft"]["hits"]}, {"00101", "00102"})
        self.assertEqual(len(data["protected"]), 1)
        self.assertEqual(data["protected"][0]["reason"], "already_paused")
        # 自然位告警可见，但只是观察，不产生上传动作/候选
        obs = data["observations"]
        self.assertTrue(any(o["kind"] == "natural_observe" and o["term"] == "demo term" and o["position"] == 18 for o in obs), obs)
        self.assertTrue(all(o["action"] == "observe" for o in obs))
        self.assertTrue(all(h["action"] != "observe" for h in data["draft"]["hits"]))

    def test_ruleset_config_export_and_validation_errors(self):
        self.import_ads("ads_S1.xlsx", F.ads_s1_xlsx(), "t6-ads-exportcfg")
        published = self.published_r1()
        # GET /config/export xlsx 可读回（含「规则」表与表头）
        resp = self.api("GET", "/api/v1/config/export?owner=common")
        self.assertEqual(resp.status, 200, resp.text[:200])
        self.assertTrue(resp.body.startswith(b"PK"))
        from openpyxl import load_workbook
        import io

        wb = load_workbook(io.BytesIO(resp.body), data_only=True)
        self.assertIn("规则", wb.sheetnames)
        headers = [c.value for c in wb["规则"][1]]
        self.assertEqual(headers, Z.LEGACY_HEADERS)
        self.assertEqual(wb["规则"]["A2"].value, "R1")
        wb.close()
        # format=json
        js = self.api("GET", f"/api/v1/config/export?ruleset_id={published['id']}&format=json")
        self.assertEqual(js.status, 200)
        self.assertEqual(js.json()["ruleset"]["id"], published["id"])
        # 保存不支持动作/层级被拒绝（422）
        bad_action = self.api(
            "POST",
            "/api/v1/rulesets",
            body={"owner": "common", "rules": [{"id": "u", "entities": ["关键词"], "action": "优化Listing", "conditions": [{"field": "点击量", "op": ">", "value": 1}]}]},
        )
        self.assertEqual(bad_action.status, 422)
        self.assertEqual(bad_action.json()["error"]["code"], "RULES_UNSUPPORTED")
        bad_entity = self.api(
            "POST",
            "/api/v1/rulesets",
            body={"owner": "common", "rules": [{"id": "u2", "entities": ["商品广告"], "action": "暂停", "conditions": [{"field": "点击量", "op": ">", "value": 1}]}]},
        )
        self.assertEqual(bad_entity.status, 422)
        bad_bid_entity = self.api(
            "POST",
            "/api/v1/rulesets",
            body={"owner": "common", "rules": [{"id": "u3", "entities": ["广告活动"], "action": "降低竞价", "bid_delta": {"type": "percent", "value": 0.1}, "conditions": [{"field": "点击量", "op": ">", "value": 1}]}]},
        )
        self.assertEqual(bad_bid_entity.status, 422)
        # 默认模板：支持规则 5 条，不包含优化Listing/检查详情页/商品广告，默认关闭
        tpl_resp = self.api("POST", "/api/v1/config/import", body={"template": "default", "owner": "common"})
        self.assertEqual(tpl_resp.status, 200, tpl_resp.text)
        tpl = tpl_resp.json()
        self.assertFalse(tpl["enabled"])
        ids = {r["id"] for r in tpl["rules"]}
        self.assertEqual(ids, {"规则1a", "规则1b", "规则2", "规则3", "规则7"})
        removed_ids = {u["rule_id"] for u in tpl["import_summary"]["removed_rules"]}
        self.assertEqual(removed_ids, {"规则4", "规则5", "规则6"})
        for rule in tpl["rules"]:
            self.assertNotIn(rule["action"], ("observe",))
            self.assertNotIn("商品广告", rule["entities"])
        # PATCH 草稿修改规则后可再次保存
        patched = self.api("PATCH", f"/api/v1/rulesets/{tpl['id']}", body={"rules": tpl["rules"] + [
            {"id": "extra", "entities": ["关键词"], "action": "暂停", "conditions": [{"field": "点击量", "op": ">", "value": 99}]}
        ]})
        self.assertEqual(patched.status, 200, patched.text)
        self.assertEqual(patched.json()["rule_count"], len(tpl["rules"]) + 1)
        # 错误：未知 ruleset / 未发布草稿不能用于复核（由 review 测试覆盖）


class TestO02OwnerIsolationAndGlobalSwitch(RuleApiTestCase):
    def test_O02_owner_isolation_and_global_switch(self):
        data = xlsx_bytes(F.ads_scope_isolation_sheets())
        self.import_ads("ads_scope.xlsx", data, "o02-scope")
        scopes = {r["product"]: r["id"] for r in self.db_query("SELECT id, product FROM scope")}
        self.assertEqual(set(scopes), {"DEMO01", "DEMO02", "未识别"})
        self.assertFalse(self.settings_rules_enabled())

        # 产品 A（DEMO01）专属启用规则并发布 → 主开关打开
        a_resp = self.api(
            "POST",
            "/api/v1/rulesets",
            body={
                "owner": "DEMO01",
                "name": "A 专属启用",
                "enabled": True,
                "rules": [
                    {"id": "A_lower", "entities": ["关键词"], "action": "降低竞价", "bid_delta": {"type": "percent", "value": 0.1}, "conditions": [{"field": "点击量", "op": ">=", "value": 10}]}
                ],
            },
        )
        self.assertEqual(a_resp.status, 200, a_resp.text)
        a_rs = a_resp.json()
        a_pub = self.api("POST", f"/api/v1/rulesets/{a_rs['id']}/publish", body={})
        self.assertEqual(a_pub.status, 200, a_pub.text)
        self.assertTrue(self.settings_rules_enabled())

        # 产品 B（DEMO02）专属禁用规则并发布 → 不得把全局主开关拉低为 false
        b_resp = self.api(
            "POST",
            "/api/v1/rulesets",
            body={
                "owner": "DEMO02",
                "name": "B 专属禁用",
                "enabled": False,
                "rules": [
                    {"id": "B_pause", "entities": ["关键词"], "action": "暂停", "conditions": [{"field": "点击量", "op": ">=", "value": 1}]}
                ],
            },
        )
        self.assertEqual(b_resp.status, 200, b_resp.text)
        b_rs = b_resp.json()
        b_pub = self.api("POST", f"/api/v1/rulesets/{b_rs['id']}/publish", body={})
        self.assertEqual(b_pub.status, 200, b_pub.text)
        self.assertEqual(b_pub.json()["state"], "published")
        self.assertFalse(b_pub.json()["enabled"])
        self.assertTrue(self.settings_rules_enabled(), "发布禁用版本不应拉低全局 rules.enabled")
        pub_event = self.db_query(
            "SELECT detail_json FROM event WHERE kind = 'ruleset_publish' AND json_extract(detail_json, '$.ruleset_id') = ?",
            (b_rs["id"],),
        )[0]
        import json as _json

        pub_detail = _json.loads(pub_event["detail_json"])
        self.assertFalse(pub_detail["master_switch_changed"])
        self.assertTrue(pub_detail["rules_enabled_setting"])

        # B 专属已发布且禁用 → 不回退 common、无命中（复核创建被拒）
        b_review = self.api("POST", "/api/v1/reviews", body={"scope_id": scopes["DEMO02"]})
        self.assertEqual(b_review.status, 422, b_review.text)
        self.assertEqual(b_review.json()["error"]["code"], "RULESET_DISABLED")
        self.assertIn("不回退", b_review.json()["error"]["message"])

        # 通用 common 启用规则并发布 → 主开关保持 true
        c_resp = self.api(
            "POST",
            "/api/v1/rulesets",
            body={
                "owner": "common",
                "name": "common 启用",
                "enabled": True,
                "rules": [
                    {"id": "C_lower", "entities": ["关键词"], "action": "降低竞价", "bid_delta": {"type": "percent", "value": 0.1}, "conditions": [{"field": "点击量", "op": ">=", "value": 1}]}
                ],
            },
        )
        self.assertEqual(c_resp.status, 200, c_resp.text)
        common_rs = c_resp.json()
        c_pub = self.api("POST", f"/api/v1/rulesets/{common_rs['id']}/publish", body={})
        self.assertEqual(c_pub.status, 200, c_pub.text)
        self.assertTrue(self.settings_rules_enabled())

        # A 专属启用仍按 A 命中；B 禁用仍不回退 common；无专属的产品回退 common
        rev_a = self.api("POST", "/api/v1/reviews", body={"scope_id": scopes["DEMO01"]})
        self.assertEqual(rev_a.status, 200, rev_a.text)
        rev_a_j = rev_a.json()
        self.assertEqual(rev_a_j["ruleset"]["id"], a_rs["id"])
        self.assertEqual(rev_a_j["ruleset"]["owner"], "DEMO01")
        self.assertGreater(rev_a_j["summary"]["total_candidates"], 0)
        self.assertTrue(any(r["rule_id"] == "A_lower" for r in rev_a_j["rows"]))

        rev_b = self.api("POST", "/api/v1/reviews", body={"scope_id": scopes["DEMO02"]})
        self.assertEqual(rev_b.status, 422, rev_b.text)
        self.assertEqual(rev_b.json()["error"]["code"], "RULESET_DISABLED")

        rev_unknown = self.api("POST", "/api/v1/reviews", body={"scope_id": scopes["未识别"]})
        self.assertEqual(rev_unknown.status, 200, rev_unknown.text)
        rev_u_j = rev_unknown.json()
        self.assertEqual(rev_u_j["ruleset"]["id"], common_rs["id"])
        self.assertEqual(rev_u_j["ruleset"]["owner"], "common")
        self.assertGreater(rev_u_j["summary"]["total_candidates"], 0)
        self.assertTrue(any(r["rule_id"] == "C_lower" for r in rev_u_j["rows"]))

        # GET /rulesets 返回的 effective 与全局开关状态清晰
        list_a = self.api("GET", "/api/v1/rulesets?owner=DEMO01").json()
        self.assertTrue(list_a["global_rules_enabled"])
        self.assertEqual(list_a["effective"]["source"], "product")
        self.assertEqual(list_a["effective"]["ruleset"]["id"], a_rs["id"])
        list_b = self.api("GET", "/api/v1/rulesets?owner=DEMO02").json()
        self.assertEqual(list_b["effective"]["source"], "product_disabled")
        self.assertIsNone(list_b["effective"]["ruleset"])
        list_u = self.api("GET", "/api/v1/rulesets?owner=%E6%9C%AA%E8%AF%86%E5%88%AB").json()
        self.assertEqual(list_u["effective"]["source"], "common")
        self.assertEqual(list_u["effective"]["ruleset"]["id"], common_rs["id"])

        # 显式全局关闭：所有产品/通用规则全部不启用，已创建复核的预览也被阻止
        off = self.api("POST", "/api/v1/rulesets/global-switch", body={"enabled": False})
        self.assertEqual(off.status, 200, off.text)
        self.assertFalse(off.json()["rules_enabled"])
        self.assertTrue(off.json()["previous"])
        self.assertFalse(self.settings_rules_enabled())
        list_after = self.api("GET", "/api/v1/rulesets?owner=DEMO01").json()
        self.assertFalse(list_after["global_rules_enabled"])
        self.assertEqual(list_after["effective"]["source"], "master_disabled")
        self.assertIsNone(list_after["effective"]["ruleset"])

        for scope_id in (scopes["DEMO01"], scopes["DEMO02"], scopes["未识别"]):
            blocked = self.api("POST", "/api/v1/reviews", body={"scope_id": scope_id})
            self.assertEqual(blocked.status, 422, blocked.text)
            self.assertEqual(blocked.json()["error"]["code"], "RULES_GLOBALLY_DISABLED")
        prev_blocked = self.api("POST", f"/api/v1/reviews/{rev_a_j['review_id']}/preview", body={})
        self.assertEqual(prev_blocked.status, 422, prev_blocked.text)
        self.assertEqual(prev_blocked.json()["error"]["code"], "RULES_GLOBALLY_DISABLED")

        # 重新打开主开关：A 恢复产品专属命中、无专属回退 common；B 仍为专属禁用不回退
        on = self.api("POST", "/api/v1/rulesets/global-switch", body={"enabled": True})
        self.assertEqual(on.status, 200, on.text)
        self.assertTrue(self.settings_rules_enabled())
        prev_ok = self.api("POST", f"/api/v1/reviews/{rev_a_j['review_id']}/preview", body={})
        self.assertEqual(prev_ok.status, 200, prev_ok.text)
        self.assertTrue(prev_ok.json()["rules_enabled"])
        rev_b2 = self.api("POST", "/api/v1/reviews", body={"scope_id": scopes["DEMO02"]})
        self.assertEqual(rev_b2.status, 422)
        self.assertEqual(rev_b2.json()["error"]["code"], "RULESET_DISABLED")
        # 全局开关接口参数校验
        bad_switch = self.api("POST", "/api/v1/rulesets/global-switch", body={"enabled": "maybe"})
        self.assertEqual(bad_switch.status, 400)


if __name__ == "__main__":
    unittest.main(verbosity=2)

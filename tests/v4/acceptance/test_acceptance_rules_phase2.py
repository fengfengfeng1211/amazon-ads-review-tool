# -*- coding: utf-8 -*-
"""T8 独立验收：第二阶段规则（旧配置导入/边界/版本/产品规则/试算）与看板规则命中展示。"""
from __future__ import annotations

import io
import json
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
import phase2_support as P  # noqa: E402


def key(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def paused_ads_sheets():
    """S1 基准 + 一条已暂停关键词 00103（点击 20）用于已暂停保护验证。"""
    sheets = F.ads_s1_sheets()
    rows = sheets[0]["rows"]
    rows.append(F.ads_row(
        entity="关键词", campaign_id="C1", campaign_name=F.C1_NAME, group_id="G1", group_name="组G1",
        state="已暂停", keyword_text="paused term", keyword_id="00103", match_type="精准", bid="0.60",
        impressions=1000, clicks=20, spend=10, sales=0, orders=0, report_start="2027-01-03", report_end="2027-01-03",
    ))
    return sheets


class TestRuleAcceptance(AcceptanceServerCase):
    def test_old_config_import_boundaries_and_defaults(self):
        # 初始默认：规则全局关闭、产品代码默认字段不变
        rows = {r["key"]: json.loads(r["value_json"]) for r in self.db_rows("SELECT key, value_json FROM settings")}
        self.assertEqual(rows["rules.enabled"], False)
        self.assertEqual(rows["product_code.separator"], "-")
        self.assertEqual(rows["product_code.segment_index"], 4)

        # 导入合成旧 config.xlsx（R1 + 5 类不支持项 + 旧设置）
        resp = P.upload_config(self.server.port, self.server.token, "config.xlsx", P.legacy_config_xlsx(), {"owner": "common"})
        self.assertEqual(resp.status, 200, resp.text)
        result = resp.json()
        summary = result["import_summary"]
        self.assertEqual(summary["supported_rules"], 1)
        self.assertEqual([r["id"] for r in result["rules"]], ["R1"])
        r1 = result["rules"][0]
        self.assertEqual(r1["action"], "lower_bid")
        self.assertEqual(r1["bid_delta"], {"type": "percent", "value": 0.1})
        self.assertEqual(r1["conditions"][0]["field"], "clicks")
        self.assertEqual(r1["conditions"][0]["value"], 10)
        # 不支持项逐项中文原因、不自动启用
        unsupported = {u["rule_id"]: u["reason"] for u in summary["unsupported"]}
        for rid in ("旧4", "旧5", "旧6", "旧7", "旧8"):
            self.assertIn(rid, unsupported)
        self.assertIn("商品广告", unsupported["旧4"])
        self.assertIn("优化Listing", unsupported["旧5"])
        self.assertIn("检查详情页", unsupported["旧6"])
        self.assertIn("产品阶段", unsupported["旧7"])
        self.assertIn("销售额", unsupported["旧8"])
        # 规则默认不启用；旧设置仅回传不覆盖新默认
        self.assertEqual(result["state"], "draft")
        self.assertFalse(result["enabled"])
        self.assertEqual(result["legacy_settings"].get("广告活动名称分隔符"), "_")
        self.assertEqual(result["legacy_settings"].get("产品代码段序号"), 2)
        rows2 = {r["key"]: json.loads(r["value_json"]) for r in self.db_rows("SELECT key, value_json FROM settings")}
        self.assertEqual(rows2["rules.enabled"], False)
        self.assertEqual(rows2["product_code.separator"], "-")
        self.assertEqual(rows2["product_code.segment_index"], 4)
        # 不支持项没有被写入规则表
        self.assertNotIn("优化Listing", json.dumps(result["rules"], ensure_ascii=False))
        self.assertNotIn("检查详情页", json.dumps(result["rules"], ensure_ascii=False))

        # 默认模板：5 条白名单规则，移除 4/5/6，默认关闭，无越界动作/实体
        tpl = P.import_default_config(self.server.port, self.server.token, owner="common")
        self.assertEqual(tpl.status, 200, tpl.text)
        tplj = tpl.json()
        self.assertFalse(tplj["enabled"])
        self.assertEqual({r["id"] for r in tplj["rules"]}, {"规则1a", "规则1b", "规则2", "规则3", "规则7"})
        self.assertEqual({u["rule_id"] for u in tplj["import_summary"]["removed_rules"]}, {"规则4", "规则5", "规则6"})
        allowed_actions = {"pause", "lower_bid", "raise_bid"}
        allowed_entities = {"关键词", "商品定向", "广告活动", "广告组"}
        for rule in tplj["rules"]:
            self.assertEqual(rule["action"] in allowed_actions, True, rule)
            self.assertTrue(set(rule["entities"]).issubset(allowed_entities), rule["entities"])

        # 严格保存：不支持动作/实体/指标/自然位动作均 422 RULES_UNSUPPORTED，且不落草稿
        before_total = self.get_json("/api/v1/rulesets?owner=common")["total"]
        bad_payloads = [
            {"owner": "common", "rules": [{"id": "u1", "entities": ["关键词"], "action": "优化Listing", "conditions": [{"field": "展示量", "op": ">", "value": 1}]}]},
            {"owner": "common", "rules": [{"id": "u2", "entities": ["关键词"], "action": "检查详情页", "conditions": [{"field": "点击量", "op": ">", "value": 1}]}]},
            {"owner": "common", "rules": [{"id": "u3", "entities": ["商品广告"], "action": "暂停", "conditions": [{"field": "点击量", "op": ">", "value": 1}]}]},
            {"owner": "common", "rules": [{"id": "u4", "entities": ["广告活动"], "action": "降低竞价", "bid_delta": {"type": "percent", "value": 0.1}, "conditions": [{"field": "点击量", "op": ">", "value": 1}]}]},
            {"owner": "common", "rules": [{"id": "u5", "entities": ["广告组"], "action": "提高竞价", "bid_delta": {"type": "percent", "value": 0.1}, "conditions": [{"field": "点击量", "op": ">", "value": 1}]}]},
            {"owner": "common", "rules": [{"id": "u6", "entities": ["关键词"], "action": "降低竞价", "bid_delta": {"type": "percent", "value": 0.1}, "conditions": [{"field": "销售额", "op": "<", "value": 10}]}]},
            {"owner": "common", "rules": [{"id": "u7", "entities": ["关键词"], "action": "降低竞价", "bid_delta": {"type": "percent", "value": 0.1}, "conditions": [{"field": "ROAS", "op": "<", "value": 2}]}]},
            {"owner": "common", "rules": [{"id": "u8", "entities": ["关键词"], "action": "降低竞价", "bid_delta": {"type": "percent", "value": 0.1}, "conditions": [{"field": "产品阶段", "op": "=", "value": "新品期"}]}]},
            {"owner": "common", "rules": [{"id": "u9", "entities": ["关键词"], "action": "暂停", "scope": "自然位", "rank_condition": {"op": "<=", "position": 10}}]},
            {"owner": "common", "rules": [{"id": "u10", "entities": ["关键词"], "action": "创建", "conditions": [{"field": "点击量", "op": ">", "value": 1}]}]},
            {"owner": "common", "rules": [{"id": "u11", "entities": ["关键词"], "action": "存档", "conditions": [{"field": "点击量", "op": ">", "value": 1}]}]},
            {"owner": "common", "rules": [{"id": "u12", "entities": ["商品定向"], "action": "添加否定词", "conditions": [{"field": "点击量", "op": ">", "value": 1}]}]},
        ]
        for payload in bad_payloads:
            bad = P.create_ruleset(self.server.port, self.server.token, payload)
            rid = payload["rules"][0]["id"]
            self.assertEqual(bad.status, 422, f"{rid} -> {bad.status} {bad.text[:200]}")
            err = bad.json()["error"]
            if rid in ("u10", "u11", "u12"):
                # 创建/存档/否词为非法动作：严格校验以 422 RULES_INVALID 拒绝，同样不静默通过
                self.assertIn(err["code"], ("RULES_UNSUPPORTED", "RULES_INVALID"), rid)
            else:
                self.assertEqual(err["code"], "RULES_UNSUPPORTED", rid)
            self.assertTrue(err["message"], rid)
        self.assertEqual(self.get_json("/api/v1/rulesets?owner=common")["total"], before_total)
        # 非法比较符/操作符 → 422 RULES_INVALID 而非 500
        bad_op = P.create_ruleset(self.server.port, self.server.token, {
            "owner": "common", "rules": [{"id": "bo", "entities": ["关键词"], "action": "暂停", "conditions": [{"field": "点击量", "op": "≈", "value": 1}]}],
        })
        self.assertEqual(bad_op.status, 422)

        # 合法边界集合：4 类暂停 + 2 类调价 + 自然位仅观察 可保存
        valid = P.create_ruleset(self.server.port, self.server.token, {
            "owner": "common", "name": "合法边界", "enabled": False,
            "rules": [
                {"id": "p_kw", "entities": ["关键词"], "action": "暂停", "conditions": [{"field": "点击量", "op": ">=", "value": 10}]},
                {"id": "p_tg", "entities": ["商品定向"], "action": "暂停", "conditions": [{"field": "点击量", "op": ">=", "value": 10}]},
                {"id": "p_cp", "entities": ["广告活动"], "action": "暂停", "conditions": [{"field": "花费", "op": ">", "value": 50}]},
                {"id": "p_gp", "entities": ["广告组"], "action": "暂停", "conditions": [{"field": "花费", "op": ">", "value": 50}]},
                {"id": "b_kw", "entities": ["关键词"], "action": "降低竞价", "bid_delta": {"type": "percent", "value": 0.1}, "conditions": [{"field": "ACOS", "op": ">", "value": "30%"}]},
                {"id": "b_tg", "entities": ["商品定向"], "action": "提高竞价", "bid_delta": {"type": "amount", "value": 0.1}, "conditions": [{"field": "CPC", "op": "<", "value": 0.3}]},
                {"id": "obs", "action": "观察", "scope": "自然位", "rank_condition": {"op": "<=", "position": 20}},
            ],
        })
        self.assertEqual(valid.status, 200, valid.text)
        vj = valid.json()
        self.assertEqual(vj["rule_count"], 7)
        by_id = {r["id"]: r for r in vj["rules"]}
        self.assertEqual(by_id["b_kw"]["conditions"][0]["value"], 0.3)  # 30% → 0.30
        self.assertEqual(by_id["b_tg"]["bid_delta"], {"type": "amount", "value": 0.1})
        self.assertEqual(by_id["obs"]["action"], "observe")
        self.assertEqual(by_id["obs"]["scope"], "natural")
        self.assertEqual([r["action"] for r in vj["rules"] if r["id"].startswith("p_")], ["pause"] * 4)

        # 配置导出：json + xlsx 可读回旧表头并含规则
        js = self.api("GET", f"/api/v1/config/export?ruleset_id={vj['id']}&format=json")
        self.assertEqual(js.status, 200)
        self.assertEqual(js.json()["ruleset"]["id"], vj["id"])
        xl = self.api("GET", f"/api/v1/config/export?ruleset_id={vj['id']}&format=xlsx")
        self.assertEqual(xl.status, 200)
        self.assertTrue(xl.body.startswith(b"PK"))
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(xl.body))
        try:
            self.assertIn("规则", wb.sheetnames)
            self.assertEqual([c.value for c in wb["规则"][1]], P.LEGACY_CONFIG_HEADERS)
            self.assertGreaterEqual(wb["规则"].max_row, 2)
        finally:
            wb.close()

    def test_publish_versions_simulate_readonly_and_paused_observe(self):
        self.import_file("ads_S1_paused.xlsx", xlsx_bytes(paused_ads_sheets()), kind="ads", key=key("paused"))
        self.import_file("sif_history_7d.xlsx", xlsx_bytes(F.sif_history_sheets()), kind="sif", key=key("sif"))
        scope_id = self.scope("DEMO01")["scope_id"]
        self.assertEqual(self.db_one("SELECT value_json FROM settings WHERE key='rules.enabled'")["value_json"], "false")

        # 发布启用 R1 通用版本
        pub = P.r1_published(self.server.port, self.server.token)
        self.assertEqual(pub["state"], "published")
        self.assertTrue(pub["enabled"])
        self.assertEqual(self.db_one("SELECT value_json FROM settings WHERE key='rules.enabled'")["value_json"], "true")
        v1 = pub["id"]

        # 新建草稿 v2：R1 阈值 >=15、降低 20%，并加入自然位观察规则 OBS1（仅观察）
        draft_resp = P.create_ruleset(self.server.port, self.server.token, {
            "owner": "common", "name": "T8 草稿 v2", "enabled": True,
            "rules": [
                {"id": "R1", "name": "点击量>=15 降低20%", "entities": ["关键词", "商品定向"], "action": "降低竞价",
                 "bid_delta": {"type": "percent", "value": 0.2},
                 "conditions": [{"field": "点击量", "op": ">=", "value": 15}]},
                {"id": "OBS1", "name": "自然排名<=20 观察", "action": "观察", "scope": "自然位",
                 "rank_condition": {"op": "<=", "position": 20}},
            ],
        })
        self.assertEqual(draft_resp.status, 200, draft_resp.text)
        draft = draft_resp.json()
        self.assertEqual(draft["state"], "draft")
        self.assertEqual(draft["ver"], pub["ver"] + 1)

        # 试算：原版命中 2（00101/00102）→ 草案 1（00101），消失 00102；A1 建议 0.80；已暂停 00103 保护；自然位仅观察
        sim = P.simulate(self.server.port, self.server.token, draft["id"], {"scope_id": scope_id})
        self.assertEqual(sim.status, 200, sim.text)
        sj = sim.json()
        self.assertEqual(sj["base_ruleset"]["id"], v1)
        self.assertEqual(sj["summary"]["base_hits"], 2)
        self.assertEqual(sj["summary"]["draft_hits"], 1)
        self.assertEqual(sj["summary"]["added"], 0)
        self.assertEqual(sj["summary"]["removed"], 1)
        self.assertEqual({h["target_id"] for h in sj["draft"]["hits"]}, {"00101"})
        hit = sj["draft"]["hits"][0]
        self.assertEqual(hit["proposed"]["value"], 800_000)  # 1.00 - 20%
        cond = hit["conditions"][0]
        self.assertEqual(cond["field"], "clicks")
        self.assertEqual(float(cond["actual"]), 20.0)
        self.assertEqual(cond["result"], "true")
        protected = sj["protected"]
        self.assertEqual(len(protected), 1)
        self.assertEqual((protected[0]["entity"], protected[0]["reason"], protected[0]["rule_id"]),
                         ("关键词", "already_paused", "R1"))
        self.assertTrue(protected[0]["row_id"])
        obs = sj["observations"]
        self.assertTrue(any(o.get("kind") == "natural_observe" and o.get("term") == "demo term" and o.get("position") in (18, "18") for o in obs), obs)
        self.assertTrue(all(o.get("action") == "observe" for o in obs))
        # 试算只读：不发布、不改已发布/草稿、不写复核/导出
        self.assertEqual(self.get_json(f"/api/v1/rulesets/{draft['id']}")["state"], "draft")
        published_now = self.get_json(f"/api/v1/rulesets/{v1}")
        self.assertEqual(published_now["state"], "published")
        self.assertEqual(published_now["rules"][0]["conditions"][0]["value"], 10)
        self.assertEqual(self.db_count("review"), 0)
        self.assertEqual(self.db_count("export_run"), 0)
        self.assertEqual(self.db_count("action"), 0)

        # 发布 v2 → v1 归档；同 owner 仅一个 published；归档版本不可编辑
        pub2 = P.publish_ruleset(self.server.port, self.server.token, draft["id"])
        self.assertEqual(pub2.status, 200, pub2.text)
        self.assertEqual(pub2.json()["state"], "published")
        old = self.get_json(f"/api/v1/rulesets/{v1}")
        self.assertEqual(old["state"], "archived")
        published_list = self.get_json("/api/v1/rulesets?owner=common&state=published")
        self.assertEqual(published_list["total"], 1)
        self.assertEqual(published_list["items"][0]["id"], draft["id"])
        immutable = P.patch_ruleset(self.server.port, self.server.token, v1, {"name": "改名"})
        self.assertEqual(immutable.status, 409)

        # 发布禁用版本（O-02 新语义）：不再拉低全局主开关；该 common 已发布禁用 → 产品查询无命中、不回退其他版本
        disabled = P.create_ruleset(self.server.port, self.server.token, {
            "owner": "common", "name": "禁用版本", "enabled": False,
            "rules": [{"id": "R1", "entities": ["关键词"], "action": "暂停", "conditions": [{"field": "点击量", "op": ">=", "value": 10}]}],
        }).json()
        pub3 = P.publish_ruleset(self.server.port, self.server.token, disabled["id"])
        self.assertEqual(pub3.status, 200, pub3.text)
        self.assertFalse(pub3.json()["enabled"])
        self.assertEqual(self.db_one("SELECT value_json FROM settings WHERE key='rules.enabled'")["value_json"], "true")
        kw_dis = self.get_json(f"/api/v1/keywords?scope_id={scope_id}&day=2027-01-03")
        self.assertFalse(kw_dis["meta"]["rules_enabled"])
        self.assertTrue(all(r["rule_hits"] == [] for r in kw_dis["rows"]))
        common_list = self.get_json("/api/v1/rulesets?owner=common")
        self.assertTrue(common_list["global_rules_enabled"])
        self.assertEqual(common_list["effective"]["source"], "common_disabled")
        self.assertIsNone(common_list["effective"]["ruleset"])
        review_dis = P.create_review(self.server.port, self.server.token, scope_id)
        self.assertEqual(review_dis.status, 422)
        self.assertEqual(review_dis.json()["error"]["code"], "RULESET_DISABLED")
        # 显式全局主开关关闭 → 所有规则不启用；重新打开后仍受各 owner 已发布版本 enabled 约束
        off = P.api(self.server.port, self.server.token, "POST", "/api/v1/rulesets/global-switch", body={"enabled": False})
        self.assertEqual(off.status, 200, off.text)
        self.assertFalse(off.json()["rules_enabled"])
        self.assertTrue(off.json()["previous"])
        self.assertEqual(self.db_one("SELECT value_json FROM settings WHERE key='rules.enabled'")["value_json"], "false")
        review_off = P.create_review(self.server.port, self.server.token, scope_id)
        self.assertEqual(review_off.status, 422)
        self.assertEqual(review_off.json()["error"]["code"], "RULES_GLOBALLY_DISABLED")
        on = P.api(self.server.port, self.server.token, "POST", "/api/v1/rulesets/global-switch", body={"enabled": True})
        self.assertEqual(on.status, 200, on.text)
        self.assertTrue(on.json()["rules_enabled"])
        self.assertEqual(self.db_one("SELECT value_json FROM settings WHERE key='rules.enabled'")["value_json"], "true")
        kw_on = self.get_json(f"/api/v1/keywords?scope_id={scope_id}&day=2027-01-03")
        self.assertFalse(kw_on["meta"]["rules_enabled"])  # common 发布版本仍为禁用
        bad_switch = P.api(self.server.port, self.server.token, "POST", "/api/v1/rulesets/global-switch", body={"enabled": "maybe"})
        self.assertEqual(bad_switch.status, 400)

    def test_multi_product_owner_priority_fallback_and_rule_hits(self):
        scope_id = self.seed_full()  # S1 + SIF history
        # 无规则/规则关闭：三处查询 rules_enabled=false、rule_hits=[]、ruleset None
        kw0 = self.get_json(f"/api/v1/keywords?scope_id={scope_id}&day=2027-01-03")
        self.assertFalse(kw0["meta"]["rules_enabled"])
        self.assertIsNone(kw0["meta"].get("ruleset"))
        self.assertTrue(all(r["rule_hits"] == [] for r in kw0["rows"]))
        rk0 = self.get_json(f"/api/v1/ranks?scope_id={scope_id}&day=2027-01-03")
        self.assertFalse(rk0["rules_enabled"])
        self.assertTrue(all(r["rule_hits"] == [] for r in rk0["rows"]))
        det0 = self.get_json(f"/api/v1/keywords/detail?scope_id={scope_id}&term=demo+term&day=2027-01-03")
        self.assertFalse(det0["rules_enabled"])
        self.assertEqual(det0["rule_hits"], [])

        # 发布通用规则（R1 降低竞价 + OBS1 自然位观察，启用）
        pub_common = P.publish_ruleset(self.server.port, self.server.token, P.create_ruleset(self.server.port, self.server.token, {
            "owner": "common", "name": "通用 R1+观察", "enabled": True,
            "rules": [
                {"id": "R1", "name": "点击量>=10 降低10%", "entities": ["关键词", "商品定向"], "action": "降低竞价",
                 "bid_delta": {"type": "percent", "value": 0.1}, "conditions": [{"field": "点击量", "op": ">=", "value": 10}]},
                {"id": "OBS1", "name": "自然排名<=20 观察", "action": "观察", "scope": "自然位",
                 "rank_condition": {"op": "<=", "position": 20}},
            ],
        }).json()["id"]).json()
        common_id = pub_common["id"]

        # 关键词 360：命中 R1（动作 lower_bid），无观察规则混入；未命中行无假命中
        kw = self.get_json(f"/api/v1/keywords?scope_id={scope_id}&day=2027-01-03")
        self.assertTrue(kw["meta"]["rules_enabled"])
        self.assertEqual(kw["meta"]["ruleset"]["id"], common_id)
        self.assertEqual(kw["meta"]["ruleset"]["owner"], "common")
        rows = {r["term"]: r for r in kw["rows"]}
        hits = rows["demo term"]["rule_hits"]
        self.assertTrue(hits)
        self.assertTrue(all(h["action"] == "lower_bid" for h in hits))
        self.assertTrue(any(h["rule_id"] == "R1" and not h.get("observation_only") for h in hits), hits)
        self.assertTrue(all(not h.get("observation_only") for h in hits))
        self.assertEqual(rows["sif only term"]["rule_hits"], [])
        self.assertEqual(rows["variant term"]["rule_hits"], [])
        # 详情：demo term 命中 R1
        det = self.get_json(f"/api/v1/keywords/detail?scope_id={scope_id}&term=demo+term&day=2027-01-03")
        self.assertTrue(det["rules_enabled"])
        self.assertTrue(any(h["action"] == "lower_bid" for h in det["rule_hits"]), det["rule_hits"])
        # 自然位：广告动作命中 + 自然位观察（仅观察、无上传动作），纯 SIF 词只有观察
        rk = self.get_json(f"/api/v1/ranks?scope_id={scope_id}&day=2027-01-03")
        self.assertTrue(rk["rules_enabled"])
        self.assertEqual(rk["ruleset"]["id"], common_id)
        rrows = {r["term"]: r for r in rk["rows"]}
        demo_hits = rrows["demo term"]["rule_hits"]
        self.assertTrue(any(h["action"] == "lower_bid" and not h.get("observation_only") for h in demo_hits), demo_hits)
        self.assertTrue(any(h.get("observation_only") and h["action"] == "observe" and h.get("kind") == "natural_observe" for h in demo_hits), demo_hits)
        var_hits = rrows["variant term"]["rule_hits"]
        self.assertTrue(var_hits)
        self.assertTrue(all(h.get("observation_only") and h["action"] == "observe" for h in var_hits), var_hits)
        self.assertTrue(all(h["action"] != "observe" for h in rrows["demo term"]["rule_hits"] if not h.get("observation_only")))
        # 所有纯观察命中均无上传动作结论
        for h in demo_hits + var_hits:
            if h.get("observation_only"):
                self.assertEqual(h["action"], "observe")

        # 产品专属规则优先于通用：DEMO01 发布 P1（暂停点击>=5）
        prod = P.create_ruleset(self.server.port, self.server.token, {
            "owner": "DEMO01", "name": "DEMO01 专属 P1", "enabled": True,
            "rules": [{"id": "P1", "name": "点击量>=5 暂停", "entities": ["关键词"], "action": "暂停",
                       "conditions": [{"field": "点击量", "op": ">=", "value": 5}]}],
        }).json()
        P.publish_ruleset(self.server.port, self.server.token, prod["id"])
        kw_p = self.get_json(f"/api/v1/keywords?scope_id={scope_id}&day=2027-01-03")
        self.assertEqual(kw_p["meta"]["ruleset"]["id"], prod["id"])
        self.assertEqual(kw_p["meta"]["ruleset"]["owner"], "DEMO01")
        demo_row = {r["term"]: r for r in kw_p["rows"]}["demo term"]
        self.assertTrue(any(h["rule_id"] == "P1" and h["action"] == "pause" for h in demo_row["rule_hits"]), demo_row["rule_hits"])
        self.assertFalse(any(h["rule_id"] == "R1" for h in demo_row["rule_hits"]))  # 不回退/混用通用规则
        # 自然位也使用产品专属规则（不再显示通用 OBS1 观察）
        rk_p = self.get_json(f"/api/v1/ranks?scope_id={scope_id}&day=2027-01-03")
        self.assertEqual(rk_p["ruleset"]["owner"], "DEMO01")
        self.assertFalse(any(h["rule_id"] == "OBS1" for r in rk_p["rows"] for h in r["rule_hits"]))

        # 第二产品（无专属规则）回退通用规则
        pv2 = self.preview_ready("ads_S1.xlsx", F.ads_s1_xlsx(), kind="ads")
        patched = self.api("PATCH", f"/api/v1/previews/{pv2['preview_id']}",
                           body={"revision": pv2["revision"], "product_mapping": {"DEMO01": "DEMO02"}})
        self.assertEqual(patched.status, 200, patched.text)
        pv2b = patched.json()
        self.assertTrue(pv2b["can_confirm"], pv2b.get("errors"))
        self.confirm(pv2["preview_id"], pv2b["revision"], key=key("map02"))
        scope2 = self.scope("DEMO02")["scope_id"]
        kw2 = self.get_json(f"/api/v1/keywords?scope_id={scope2}&day=2027-01-03")
        self.assertTrue(kw2["meta"]["rules_enabled"])
        self.assertEqual(kw2["meta"]["ruleset"]["id"], common_id)
        self.assertEqual(kw2["meta"]["ruleset"]["owner"], "common")
        row2 = {r["term"]: r for r in kw2["rows"]}["demo term"]
        self.assertTrue(any(h["rule_id"] == "R1" for h in row2["rule_hits"]))

        # O-02 新语义：DEMO01 发布禁用新版本 → 全局主开关保持打开；DEMO01 不回退 common、无命中；
        # 其他 owner/common 不受影响（DEMO02 仍回退 common 命中 R1）
        prod_dis = P.create_ruleset(self.server.port, self.server.token, {
            "owner": "DEMO01", "name": "DEMO01 专属禁用版", "enabled": False,
            "rules": [{"id": "P2", "name": "暂停", "entities": ["关键词"], "action": "暂停",
                       "conditions": [{"field": "点击量", "op": ">=", "value": 5}]}],
        }).json()
        pub_dis = P.publish_ruleset(self.server.port, self.server.token, prod_dis["id"])
        self.assertEqual(pub_dis.status, 200, pub_dis.text)
        self.assertFalse(pub_dis.json()["enabled"])
        self.assertEqual(self.db_one("SELECT value_json FROM settings WHERE key='rules.enabled'")["value_json"], "true")
        kw_dis = self.get_json(f"/api/v1/keywords?scope_id={scope_id}&day=2027-01-03")
        self.assertFalse(kw_dis["meta"]["rules_enabled"])
        self.assertTrue(all(r["rule_hits"] == [] for r in kw_dis["rows"]))
        rk_dis = self.get_json(f"/api/v1/ranks?scope_id={scope_id}&day=2027-01-03")
        self.assertFalse(rk_dis["rules_enabled"])
        self.assertTrue(all(r["rule_hits"] == [] for r in rk_dis["rows"]))
        dis_list = self.get_json("/api/v1/rulesets?owner=DEMO01")
        self.assertTrue(dis_list["global_rules_enabled"])
        self.assertEqual(dis_list["effective"]["source"], "product_disabled")
        self.assertIsNone(dis_list["effective"]["ruleset"])
        kw2_ok = self.get_json(f"/api/v1/keywords?scope_id={scope2}&day=2027-01-03")
        self.assertTrue(kw2_ok["meta"]["rules_enabled"])
        self.assertEqual(kw2_ok["meta"]["ruleset"]["owner"], "common")
        self.assertTrue(any(h["rule_id"] == "R1" for h in {r["term"]: r for r in kw2_ok["rows"]}["demo term"]["rule_hits"]))
        # DEMO01 创建复核被拒（专属禁用不回退 common）
        rev_dis = P.create_review(self.server.port, self.server.token, scope_id)
        self.assertEqual(rev_dis.status, 422)
        self.assertEqual(rev_dis.json()["error"]["code"], "RULESET_DISABLED")

        # 显式全局主开关关闭：所有 owner/common 全部不启用（master_disabled），复核被阻止
        off = P.api(self.server.port, self.server.token, "POST", "/api/v1/rulesets/global-switch", body={"enabled": False})
        self.assertEqual(off.status, 200, off.text)
        self.assertFalse(off.json()["rules_enabled"])
        self.assertTrue(off.json()["previous"])
        self.assertEqual(self.db_one("SELECT value_json FROM settings WHERE key='rules.enabled'")["value_json"], "false")
        for sid in (scope_id, scope2):
            kw_off = self.get_json(f"/api/v1/keywords?scope_id={sid}&day=2027-01-03")
            self.assertFalse(kw_off["meta"]["rules_enabled"])
            self.assertTrue(all(r["rule_hits"] == [] for r in kw_off["rows"]))
        master_list = self.get_json("/api/v1/rulesets?owner=common")
        self.assertFalse(master_list["global_rules_enabled"])
        self.assertEqual(master_list["effective"]["source"], "master_disabled")
        self.assertIsNone(master_list["effective"]["ruleset"])
        for sid in (scope_id, scope2):
            blocked = P.create_review(self.server.port, self.server.token, sid)
            self.assertEqual(blocked.status, 422, blocked.text)
            self.assertEqual(blocked.json()["error"]["code"], "RULES_GLOBALLY_DISABLED")
        # 重新打开主开关：DEMO02 回退 common 恢复命中；DEMO01 仍为专属禁用、不回退 common
        on = P.api(self.server.port, self.server.token, "POST", "/api/v1/rulesets/global-switch", body={"enabled": True})
        self.assertEqual(on.status, 200, on.text)
        self.assertTrue(on.json()["rules_enabled"])
        self.assertFalse(on.json()["previous"])
        self.assertEqual(self.db_one("SELECT value_json FROM settings WHERE key='rules.enabled'")["value_json"], "true")
        kw2_back = self.get_json(f"/api/v1/keywords?scope_id={scope2}&day=2027-01-03")
        self.assertTrue(kw2_back["meta"]["rules_enabled"])
        self.assertEqual(kw2_back["meta"]["ruleset"]["owner"], "common")
        kw_dis_back = self.get_json(f"/api/v1/keywords?scope_id={scope_id}&day=2027-01-03")
        self.assertFalse(kw_dis_back["meta"]["rules_enabled"])
        self.assertTrue(all(r["rule_hits"] == [] for r in kw_dis_back["rows"]))
        # 全局开关参数校验
        bad_switch = P.api(self.server.port, self.server.token, "POST", "/api/v1/rulesets/global-switch", body={"enabled": "maybe"})
        self.assertEqual(bad_switch.status, 400)


    def test_metric_whitelist_unknown_zero_denominator_and_missing_field_not_hit(self):
        # 8 项指标白名单均可保存
        metrics = ["转化率", "ACOS", "CPC", "点击量", "订单数", "花费", "展示量", "点击率"]
        rules = [
            {"id": f"m{i}", "name": f"指标{i}", "entities": ["关键词"], "action": "暂停",
             "conditions": [{"field": f, "op": ">=", "value": 0}]}
            for i, f in enumerate(metrics)
        ]
        created = P.create_ruleset(self.server.port, self.server.token, {"owner": "common", "name": "指标白名单", "enabled": False, "rules": rules})
        self.assertEqual(created.status, 200, created.text)
        self.assertEqual(created.json()["rule_count"], 8)

        # S1：A1 ACOS=10/40=25%，A2 sales=0（分母 0，ACOS 未知）；另导入 01-04 关键词行缺销售额（字段缺失）
        self.import_file("ads_S1.xlsx", F.ads_s1_xlsx(), kind="ads", key=key("s1"))
        missing_sales = xlsx_bytes(B.simple_ads_sheets("2027-01-04", [{
            "campaign_id": "C1", "campaign_name": F.C1_NAME, "group_id": "G1",
            "keyword_id": "00101", "term": "demo term", "match_type": "精准", "state": "已启用",
            "bid": "1.00", "metrics": (1000, 20, 10, None, 2),
        }]))
        self.import_file("ads_missing_sales.xlsx", missing_sales, kind="ads", key=key("ms"))
        scope_id = self.scope("DEMO01")["scope_id"]

        # 规则：点击量>=10 且 ACOS<30% → 降低竞价；分母 0 / 缺字段应未知不命中
        rs = P.create_ruleset(self.server.port, self.server.token, {
            "owner": "common", "name": "ACOS 未知不命中", "enabled": True,
            "rules": [{"id": "R_ACOS", "entities": ["关键词"], "action": "降低竞价",
                       "bid_delta": {"type": "percent", "value": 0.1},
                       "conditions": [{"field": "点击量", "op": ">=", "value": 10},
                                      {"field": "ACOS", "op": "<", "value": 0.3, "logic": "且"}]}],
        }).json()
        P.publish_ruleset(self.server.port, self.server.token, rs["id"])
        rv = P.create_review(self.server.port, self.server.token, scope_id, {"day": "2027-01-03"}).json()
        ids = [str(r["target_id"]) for r in rv["rows"]]
        self.assertEqual(ids, ["00101"])  # A1 命中；A2 分母 0 → 未知不命中
        self.assertEqual(rv["rows"][0]["proposed_action"], "lower_bid")
        self.assertEqual(rv["rows"][0]["proposed_bid_u"], 900_000)
        # 缺销售额字段的行同样未知不命中（0 行候选）
        rv_missing = P.create_review(self.server.port, self.server.token, scope_id, {"day": "2027-01-04"}).json()
        self.assertEqual(rv_missing["summary"]["total_candidates"], 0)
        self.assertEqual(rv_missing["rows"], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)

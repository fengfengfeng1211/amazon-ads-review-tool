# -*- coding: utf-8 -*-
"""T12 独立验收：FR-47 设置项管理 API（T10）。

独立于实现方 tests/v4/test_settings_api.py，从外部 HTTP 契约核对：
- GET /api/v1/settings 的 schema/默认值/中文标签/分组/只读标记/约束/鉴权；
- PUT /api/v1/settings 的部分更新、全部可编辑键、类型/范围/格式/分段/关系校验、
  422 中文错误含 field/value/key/trace_id、整批原子性、无变化幂等、仅变化时写事件；
- 持久化（settings 表 + 重启服务后保留）、默认值不被污染、rules.enabled 只读、
  业务数据表不被触碰。
仅使用合成数据和隔离临时数据目录。
"""
from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
TESTS_V4 = HERE.parent
REPO_ROOT = TESTS_V4.parents[1]
for p in (str(HERE), str(TESTS_V4), str(REPO_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from base import AcceptanceServerCase, S, F, B, xlsx_bytes  # noqa: E402
from conftest import start_server  # noqa: E402
from aoas_ads.api.app import LocalApplication  # noqa: E402

CJK_RE = re.compile(r"[\u4e00-\u9fff]")

EXPECTED_KEYS = [
    "general.reference_day",
    "general.currency",
    "general.timezone",
    "product_code.separator",
    "product_code.segment_index",
    "product_code.sku_fallback",
    "product_code.sku_prefix_legacy_regex_fallback",
    "product_code.legacy_mapping_enabled",
    "product_code.n_column_fallback",
    "product_phase.new_max_days",
    "product_phase.growth_max_days",
    "value_tier.rank_bands",
    "value_tier.aba_bands",
    "value_tier.total_bands",
    "value_tier.aba_main_max",
    "window.default_days",
    "overview.compare_day",
    "rules.enabled",
]
EDITABLE_KEYS = [k for k in EXPECTED_KEYS if k != "rules.enabled"]

ALL_VALID = {
    "general.reference_day": "2027-01-03",
    "general.currency": "USD",
    "general.timezone": "Asia/Shanghai",
    "product_code.separator": "_",
    "product_code.segment_index": 5,
    "product_code.sku_fallback": False,
    "product_code.sku_prefix_legacy_regex_fallback": False,
    "product_code.legacy_mapping_enabled": True,
    "product_code.n_column_fallback": True,
    "product_phase.new_max_days": 40,
    "product_phase.growth_max_days": 120,
    "value_tier.rank_bands": [
        {"max_position": 3, "coef": 5},
        {"max_position": 10, "coef": 3},
        {"max_position": None, "coef": 1},
    ],
    "value_tier.aba_bands": [
        {"max_rank": 500, "coef": 5},
        {"max_rank": None, "coef": 2},
    ],
    "value_tier.total_bands": [
        {"min": 6, "max": None, "label": "高"},
        {"min": 3, "max": 5, "label": "中"},
        {"min": 0, "max": 2, "label": "低"},
    ],
    "value_tier.aba_main_max": 2_000_000,
    "window.default_days": 7,
    "overview.compare_day": "2027-01-02",
}
assert sorted(ALL_VALID) == sorted(EDITABLE_KEYS)


class TestSettingsAcceptance(AcceptanceServerCase):
    def _get(self, *, token: bool = True):
        return self.api("GET", "/api/v1/settings", token=token)

    def _put(self, values, *, token: bool = True):
        return self.api("PUT", "/api/v1/settings", body={"values": values}, token=token)

    def _settings(self):
        return self._get().json()

    def _event_rows(self):
        return self.db_rows("SELECT id, kind, detail_json, at FROM event WHERE kind = 'settings_update' ORDER BY rowid")

    def _business_counts(self):
        return {
            t: self.db_count(t)
            for t in ("scope", "batch", "snapshot", "ad_row", "rank_day", "tracked",
                      "rule_set", "review", "export_run", "action")
        }

    def _assert_error(self, resp, status, code, *, field_contains=None, value_present=True, has_key=False):
        self.assertEqual(resp.status, status, f"{code}: {resp.text[:500]}")
        err = resp.json().get("error") or {}
        self.assertEqual(err.get("code"), code, err)
        self.assertTrue(CJK_RE.search(err.get("message", "")), f"message 非中文: {err}")
        self.assertTrue(CJK_RE.search(err.get("hint", "")), f"hint 非中文: {err}")
        self.assertTrue(err.get("trace_id"), f"缺 trace_id: {err}")
        if field_contains:
            self.assertIn(field_contains, err.get("field", ""), err)
        if value_present:
            self.assertIn("value", err, err)
        if has_key:
            self.assertTrue(err.get("key"), err)
        return err

    def test_get_schema_defaults_labels_groups_readonly_and_auth(self):
        # 鉴权：无 token 401
        self.assertEqual(self._get(token=False).status, 401)

        resp = self._get()
        self.assertEqual(resp.status, 200, resp.text)
        data = resp.json()
        self.assertEqual(sorted(data["values"].keys()), sorted(EXPECTED_KEYS))
        self.assertEqual(sorted(data["defaults"].keys()), sorted(EXPECTED_KEYS))
        self.assertEqual(data["values"], data["defaults"])  # 初始无覆盖
        self.assertEqual(data["readonly_keys"], ["rules.enabled"])
        self.assertEqual(sorted(data["editable_keys"]), sorted(EDITABLE_KEYS))
        self.assertEqual(len(data["items"]), 18)
        self.assertEqual(sorted(i["key"] for i in data["items"]), sorted(EXPECTED_KEYS))

        for item in data["items"]:
            self.assertTrue(CJK_RE.search(item["label"]), item)
            self.assertTrue(CJK_RE.search(item["description"]), item)
            self.assertTrue(CJK_RE.search(item["group_label"]), item)
            self.assertIn(item["type"], ("string", "integer", "boolean", "date", "array"))
            self.assertIsInstance(item["constraints"], dict)
            self.assertEqual(item["value"], data["values"][item["key"]])
            self.assertEqual(item["default"], data["defaults"][item["key"]])
            if item["key"] == "rules.enabled":
                self.assertFalse(item["editable"])
                self.assertTrue(item.get("readonly_reason"))
            else:
                self.assertTrue(item["editable"])

        # 分组：7 组中文标签，键不重不漏
        groups = data["groups"]
        self.assertEqual(len(groups), 7)
        self.assertEqual({g["id"] for g in groups},
                         {"general", "product_code", "product_phase", "value_tier", "window", "overview", "rules"})
        grouped = [k for g in groups for k in g["keys"]]
        self.assertEqual(sorted(grouped), sorted(EXPECTED_KEYS))
        self.assertEqual(len(grouped), len(set(grouped)))
        for g in groups:
            self.assertTrue(CJK_RE.search(g["label"]), g)

        # 关键约束暴露给前端（默认值来自已确认口径）
        by_key = {i["key"]: i for i in data["items"]}
        self.assertEqual(by_key["general.currency"]["default"], "")
        self.assertEqual(by_key["general.timezone"]["default"], "")
        self.assertEqual(by_key["product_code.separator"]["default"], "-")
        self.assertEqual(by_key["product_code.segment_index"]["default"], 4)
        self.assertEqual(by_key["product_code.sku_fallback"]["default"], True)
        self.assertEqual(by_key["product_code.legacy_mapping_enabled"]["default"], False)
        self.assertEqual(by_key["product_phase.new_max_days"]["default"], 30)
        self.assertEqual(by_key["product_phase.growth_max_days"]["default"], 90)
        self.assertEqual(by_key["window.default_days"]["default"], 1)
        self.assertEqual(by_key["value_tier.aba_main_max"]["default"], 1_000_000)
        self.assertEqual(by_key["value_tier.rank_bands"]["default"][0], {"max_position": 5, "coef": 4})
        self.assertEqual(by_key["value_tier.total_bands"]["default"][-1], {"min": 0, "max": 2, "label": "低"})
        self.assertEqual(by_key["general.currency"]["constraints"].get("pattern"), "^[A-Z]{3}$")
        self.assertIn("less_than", by_key["product_phase.new_max_days"]["constraints"])
        self.assertEqual(by_key["rules.enabled"]["constraints"].get("readonly_by"), "rules_global_switch")

        # rules 全局开关只读展示信息
        rgs = data["rules_global_switch"]
        self.assertEqual(rgs["key"], "rules.enabled")
        self.assertIs(rgs["current"], False)
        self.assertIn("global-switch", rgs["control_endpoint"])
        self.assertEqual(data["meta"]["settings_schema_version"], 1)

    def test_put_all_editable_keys_persists_event_restart_and_no_business_change(self):
        # 先导入合成数据，证明 PUT 不触碰业务表
        self.import_file("ads_S1.xlsx", F.ads_s1_xlsx(), kind="ads", key="t12-set-ads")
        before_business = self._business_counts()
        before_events = self._event_rows()
        before_rules = self._settings()["values"]["rules.enabled"]

        resp = self._put(ALL_VALID)
        self.assertEqual(resp.status, 200, resp.text[:1500])
        data = resp.json()
        self.assertFalse(data["no_change"])
        self.assertEqual(sorted(data["updated_keys"]), sorted(EDITABLE_KEYS))
        self.assertEqual(data["unchanged_keys"], [])
        self.assertTrue(data["event_id"])
        self.assertEqual(data["saved_at"], self.clock())
        for key, value in ALL_VALID.items():
            self.assertEqual(data["values"][key], value, key)
            self.assertEqual(data["defaults"][key], self._get_default(key), f"默认值被污染: {key}")

        # settings 表逐键持久化
        stored = {r["key"]: json.loads(r["value_json"]) for r in self.db_rows("SELECT key, value_json FROM settings")}
        for key, value in ALL_VALID.items():
            self.assertEqual(stored.get(key), value, key)
        self.assertFalse(stored.get("rules.enabled", False))

        # 事件：仅新增 1 条 settings_update，detail 记录 source/keys/changes
        after_events = self._event_rows()
        self.assertEqual(len(after_events) - len(before_events), 1, after_events)
        ev = [e for e in after_events if e["id"] == data["event_id"]][0]
        self.assertEqual(ev["kind"], "settings_update")
        detail = json.loads(ev["detail_json"])
        self.assertEqual(detail["source"], "settings_api")
        self.assertEqual(sorted(detail["keys"]), sorted(EDITABLE_KEYS))
        changes = {c["key"]: c for c in detail["changes"]}
        self.assertEqual(sorted(changes), sorted(EDITABLE_KEYS))
        for key, value in ALL_VALID.items():
            self.assertEqual(changes[key]["to"], value, key)
            self.assertIn("from", changes[key])

        # 业务表与 rules.enabled 不变
        self.assertEqual(self._business_counts(), before_business)
        self.assertEqual(self._settings()["values"]["rules.enabled"], before_rules)

        # 无变化提交：200 no-op，不新增事件，不新增 settings 更新时间
        events_now = len(self._event_rows())
        noop = self._put(ALL_VALID)
        self.assertEqual(noop.status, 200, noop.text)
        nd = noop.json()
        self.assertTrue(nd["no_change"])
        self.assertEqual(nd["updated"], [])
        self.assertEqual(nd["updated_keys"], [])
        self.assertEqual(sorted(nd["unchanged_keys"]), sorted(EDITABLE_KEYS))
        self.assertIsNone(nd["event_id"])
        self.assertEqual(len(self._event_rows()), events_now)
        empty = self._put({})
        self.assertEqual(empty.status, 200, empty.text)
        self.assertTrue(empty.json()["no_change"])
        self.assertIsNone(empty.json()["event_id"])

        # 停止并重新启动服务（同一隔离目录）后保留；默认值仍为原默认
        self.server.stop()
        self.app = LocalApplication(self.config, clock=self.clock)
        self.server = start_server(self.app)
        after_restart = self._settings()
        for key, value in ALL_VALID.items():
            self.assertEqual(after_restart["values"][key], value, key)
        self.assertEqual(after_restart["values"]["rules.enabled"], before_rules)
        self.assertEqual(after_restart["defaults"]["product_code.separator"], "-")
        self.assertEqual(after_restart["defaults"]["window.default_days"], 1)

    def _get_default(self, key):
        # 默认值为已确认口径（与 DEFAULT_SETTINGS 对齐）
        return {
            "general.reference_day": None, "general.currency": "", "general.timezone": "",
            "product_code.separator": "-", "product_code.segment_index": 4,
            "product_code.sku_fallback": True, "product_code.sku_prefix_legacy_regex_fallback": True,
            "product_code.legacy_mapping_enabled": False, "product_code.n_column_fallback": False,
            "product_phase.new_max_days": 30, "product_phase.growth_max_days": 90,
            "value_tier.rank_bands": [
                {"max_position": 5, "coef": 4}, {"max_position": 15, "coef": 3},
                {"max_position": 48, "coef": 2}, {"max_position": None, "coef": 1},
            ],
            "value_tier.aba_bands": [
                {"max_rank": 10000, "coef": 4}, {"max_rank": 200000, "coef": 3},
                {"max_rank": 500000, "coef": 2}, {"max_rank": None, "coef": 1},
            ],
            "value_tier.total_bands": [
                {"min": 5, "max": None, "label": "高"},
                {"min": 3, "max": 4, "label": "中"},
                {"min": 0, "max": 2, "label": "低"},
            ],
            "value_tier.aba_main_max": 1_000_000,
            "window.default_days": 1,
            "overview.compare_day": None,
            "rules.enabled": False,
        }[key]

    def test_put_edge_valid_values_clear_and_null(self):
        # 先写入非默认值，再验证清空/边界归一化与事件 from/to
        first = self._put({"general.currency": "CNY", "general.timezone": "UTC",
                           "general.reference_day": "2027-02-28", "overview.compare_day": "2027-01-31",
                           "value_tier.aba_main_max": None, "window.default_days": 30,
                           "product_code.segment_index": 20, "product_code.separator": "|"})
        self.assertEqual(first.status, 200, first.text)

        # 空串/null 归一化
        second = self._put({
            "general.currency": "", "general.timezone": "",
            "general.reference_day": "", "overview.compare_day": "   ",
            "value_tier.aba_main_max": None,
            "product_phase.new_max_days": 1, "product_phase.growth_max_days": 2,
        })
        self.assertEqual(second.status, 200, second.text)
        d2 = second.json()
        for key, expected in (("general.currency", ""), ("general.timezone", ""),
                              ("general.reference_day", None), ("overview.compare_day", None),
                              ("value_tier.aba_main_max", None)):
            self.assertEqual(d2["values"][key], expected, key)
        changes = {c["key"]: c for c in json.loads(self._event_rows()[-1]["detail_json"])["changes"]}
        self.assertEqual(changes["general.currency"]["from"], "CNY")
        self.assertEqual(changes["general.currency"]["to"], "")
        self.assertEqual(changes["overview.compare_day"]["from"], "2027-01-31")
        self.assertIsNone(changes["overview.compare_day"]["to"])
        self.assertEqual(d2["values"]["product_phase.new_max_days"], 1)
        self.assertEqual(d2["values"]["product_phase.growth_max_days"], 2)

        # 同时合法成对更新产品阶段
        pair = self._put({"product_phase.new_max_days": 100, "product_phase.growth_max_days": 120})
        self.assertEqual(pair.status, 200, pair.text)
        # 单边合法递增也允许（new 100 < growth 120 已成立时改成 110）
        single = self._put({"product_phase.new_max_days": 110})
        self.assertEqual(single.status, 200, single.text)
        self.assertEqual(single.json()["values"]["product_phase.new_max_days"], 110)

    def test_put_invalid_matrix_422_chinese_errors_and_atomicity(self):
        self.import_file("ads_S1.xlsx", F.ads_s1_xlsx(), kind="ads", key="t12-invalid-ads")
        self.assertEqual(self._put({"general.currency": "USD", "window.default_days": 7}).status, 200)
        baseline_values = self._settings()["values"]
        baseline_events = len(self._event_rows())
        baseline_settings_rows = self.db_count("settings")
        baseline_business = self._business_counts()

        cases = [
            # (values, status, code, field_contains, key_expected)
            ({"general.nope": 1}, 422, "UNKNOWN_SETTING_KEY", "general.nope", False),
            ({"rules.enabled": True}, 422, "SETTING_READONLY", "rules.enabled", True),
            ({"rules.enabled": False}, 422, "SETTING_READONLY", "rules.enabled", True),
            ({"general.currency": "usd"}, 422, "INVALID_SETTING_FORMAT", "general.currency", True),
            ({"general.currency": "US"}, 422, "INVALID_SETTING_FORMAT", "general.currency", True),
            ({"general.currency": "USDX"}, 422, "INVALID_SETTING_FORMAT", "general.currency", True),
            ({"general.currency": 123}, 422, "INVALID_SETTING_TYPE", "general.currency", True),
            ({"general.timezone": "not a tz"}, 422, "INVALID_SETTING_FORMAT", "general.timezone", True),
            ({"general.timezone": "Asia/"}, 422, "INVALID_SETTING_FORMAT", "general.timezone", True),
            ({"general.timezone": 9}, 422, "INVALID_SETTING_TYPE", "general.timezone", True),
            ({"product_code.separator": ""}, 422, "INVALID_SETTING_FORMAT", "product_code.separator", True),
            ({"product_code.separator": "a b"}, 422, "INVALID_SETTING_FORMAT", "product_code.separator", True),
            ({"product_code.separator": "123456789"}, 422, "INVALID_SETTING_FORMAT", "product_code.separator", True),
            ({"product_code.separator": 3}, 422, "INVALID_SETTING_TYPE", "product_code.separator", True),
            ({"product_code.segment_index": 0}, 422, "INVALID_SETTING_RANGE", "product_code.segment_index", True),
            ({"product_code.segment_index": 21}, 422, "INVALID_SETTING_RANGE", "product_code.segment_index", True),
            ({"product_code.segment_index": True}, 422, "INVALID_SETTING_TYPE", "product_code.segment_index", True),
            ({"product_code.segment_index": "5"}, 422, "INVALID_SETTING_TYPE", "product_code.segment_index", True),
            ({"product_code.segment_index": 4.0}, 422, "INVALID_SETTING_TYPE", "product_code.segment_index", True),
            ({"product_code.sku_fallback": "false"}, 422, "INVALID_SETTING_TYPE", "product_code.sku_fallback", True),
            ({"product_code.n_column_fallback": 1}, 422, "INVALID_SETTING_TYPE", "product_code.n_column_fallback", True),
            ({"general.reference_day": "2027-2-3"}, 422, "INVALID_SETTING_FORMAT", "general.reference_day", True),
            ({"general.reference_day": "2027-02-30"}, 422, "INVALID_SETTING_FORMAT", "general.reference_day", True),
            ({"general.reference_day": 20270103}, 422, "INVALID_SETTING_TYPE", "general.reference_day", True),
            ({"overview.compare_day": "not-date"}, 422, "INVALID_SETTING_FORMAT", "overview.compare_day", True),
            ({"product_phase.new_max_days": 0}, 422, "INVALID_SETTING_RANGE", "product_phase.new_max_days", True),
            ({"product_phase.growth_max_days": 3651}, 422, "INVALID_SETTING_RANGE", "product_phase.growth_max_days", True),
            ({"product_phase.new_max_days": True}, 422, "INVALID_SETTING_TYPE", "product_phase.new_max_days", True),
            ({"product_phase.new_max_days": 120}, 422, "INVALID_SETTING_RELATION", "product_phase.new_max_days", True),
            ({"product_phase.growth_max_days": 30}, 422, "INVALID_SETTING_RELATION", "product_phase.growth_max_days", True),
            ({"product_phase.new_max_days": 100, "product_phase.growth_max_days": 100},
             422, "INVALID_SETTING_RELATION", "product_phase.new_max_days", True),
            ({"value_tier.aba_main_max": -1}, 422, "INVALID_SETTING_RANGE", "value_tier.aba_main_max", True),
            ({"value_tier.aba_main_max": 1_000_000_001}, 422, "INVALID_SETTING_RANGE", "value_tier.aba_main_max", True),
            ({"value_tier.aba_main_max": False}, 422, "INVALID_SETTING_TYPE", "value_tier.aba_main_max", True),
            ({"window.default_days": 0}, 422, "INVALID_SETTING_RANGE", "window.default_days", True),
            ({"window.default_days": 3651}, 422, "INVALID_SETTING_RANGE", "window.default_days", True),
            ({"window.default_days": True}, 422, "INVALID_SETTING_TYPE", "window.default_days", True),
            # rank_bands
            ({"value_tier.rank_bands": "x"}, 422, "INVALID_SETTING_TYPE", "value_tier.rank_bands", True),
            ({"value_tier.rank_bands": []}, 422, "INVALID_SETTING_RANGE", "value_tier.rank_bands", True),
            ({"value_tier.rank_bands": [{"max_position": i + 1, "coef": 1} for i in range(20)] + [{"max_position": None, "coef": 1}]},
             422, "INVALID_SETTING_RANGE", "value_tier.rank_bands", True),
            ({"value_tier.rank_bands": ["x"]}, 422, "INVALID_SETTING_TYPE", "value_tier.rank_bands[0]", True),
            ({"value_tier.rank_bands": [{"coef": 1}]}, 422, "INVALID_SETTING_VALUE", "value_tier.rank_bands[0].max_position", True),
            ({"value_tier.rank_bands": [{"max_position": None}]}, 422, "INVALID_SETTING_VALUE", "value_tier.rank_bands[0].coef", True),
            ({"value_tier.rank_bands": [{"max_position": None, "coef": 1, "x": 1}]},
             422, "INVALID_SETTING_VALUE", "value_tier.rank_bands[0].x", True),
            ({"value_tier.rank_bands": [{"max_position": 5, "coef": -1}, {"max_position": None, "coef": 1}]},
             422, "INVALID_SETTING_RANGE", "value_tier.rank_bands[0].coef", True),
            ({"value_tier.rank_bands": [{"max_position": 5, "coef": 101}, {"max_position": None, "coef": 1}]},
             422, "INVALID_SETTING_RANGE", "value_tier.rank_bands[0].coef", True),
            ({"value_tier.rank_bands": [{"max_position": 5, "coef": True}, {"max_position": None, "coef": 1}]},
             422, "INVALID_SETTING_TYPE", "value_tier.rank_bands[0].coef", True),
            ({"value_tier.rank_bands": [{"max_position": 0, "coef": 1}, {"max_position": None, "coef": 1}]},
             422, "INVALID_SETTING_RANGE", "value_tier.rank_bands[0].max_position", True),
            ({"value_tier.rank_bands": [{"max_position": 5, "coef": 1}, {"max_position": 5, "coef": 1}, {"max_position": None, "coef": 1}]},
             422, "INVALID_SETTING_BANDS", "value_tier.rank_bands", True),
            ({"value_tier.rank_bands": [{"max_position": 10, "coef": 1}, {"max_position": 5, "coef": 1}, {"max_position": None, "coef": 1}]},
             422, "INVALID_SETTING_BANDS", "value_tier.rank_bands", True),
            ({"value_tier.rank_bands": [{"max_position": None, "coef": 1}, {"max_position": 5, "coef": 1}]},
             422, "INVALID_SETTING_BANDS", "value_tier.rank_bands[0].max_position", True),
            ({"value_tier.rank_bands": [{"max_position": 5, "coef": 1}]},
             422, "INVALID_SETTING_BANDS", "value_tier.rank_bands", True),
            # aba_bands
            ({"value_tier.aba_bands": [{"max_rank": 100, "coef": 2}, {"max_rank": 50, "coef": 1}, {"max_rank": None, "coef": 1}]},
             422, "INVALID_SETTING_BANDS", "value_tier.aba_bands", True),
            ({"value_tier.aba_bands": [{"max_rank": None, "coef": 2}, {"max_rank": 100, "coef": 1}]},
             422, "INVALID_SETTING_BANDS", "value_tier.aba_bands[0].max_rank", True),
            ({"value_tier.aba_bands": [{"max_rank": 100, "coef": 2}]},
             422, "INVALID_SETTING_BANDS", "value_tier.aba_bands", True),
            ({"value_tier.aba_bands": [{"max_position": 5, "coef": 1}, {"max_rank": None, "coef": 1}]},
             422, "INVALID_SETTING_VALUE", "value_tier.aba_bands[0].max_position", True),
            # total_bands
            ({"value_tier.total_bands": "x"}, 422, "INVALID_SETTING_TYPE", "value_tier.total_bands", True),
            ({"value_tier.total_bands": []}, 422, "INVALID_SETTING_RANGE", "value_tier.total_bands", True),
            ({"value_tier.total_bands": [{"min": 1, "max": None, "label": "高"}]},
             422, "INVALID_SETTING_BANDS", "value_tier.total_bands", True),
            ({"value_tier.total_bands": [{"min": 0, "max": 5, "label": "低"}, {"min": 7, "max": None, "label": "高"}]},
             422, "INVALID_SETTING_BANDS", "value_tier.total_bands", True),
            ({"value_tier.total_bands": [{"min": 0, "max": 5, "label": "低"}, {"min": 4, "max": None, "label": "高"}]},
             422, "INVALID_SETTING_BANDS", "value_tier.total_bands", True),
            ({"value_tier.total_bands": [{"min": 0, "max": 5, "label": "低"}, {"min": 6, "max": 8, "label": "高"}]},
             422, "INVALID_SETTING_BANDS", "value_tier.total_bands", True),
            ({"value_tier.total_bands": [{"min": 0, "max": None, "label": "低"}, {"min": 1, "max": 2, "label": "高"}]},
             422, "INVALID_SETTING_BANDS", "value_tier.total_bands", True),
            ({"value_tier.total_bands": [{"min": 5, "max": 2, "label": "低"}]},
             422, "INVALID_SETTING_BANDS", "value_tier.total_bands[0].max", True),
            ({"value_tier.total_bands": [{"min": 0, "max": 5, "label": "同"}, {"min": 6, "max": None, "label": "同"}]},
             422, "INVALID_SETTING_VALUE", "value_tier.total_bands[1].label", True),
            ({"value_tier.total_bands": [{"min": 0, "max": None}]},
             422, "INVALID_SETTING_VALUE", "value_tier.total_bands[0].label", True),
            ({"value_tier.total_bands": [{"min": 0, "label": "低"}]},
             422, "INVALID_SETTING_VALUE", "value_tier.total_bands[0].max", True),
            ({"value_tier.total_bands": [{"min": 0, "max": None, "label": "低", "extra": 1}]},
             422, "INVALID_SETTING_VALUE", "value_tier.total_bands[0].extra", True),
            ({"value_tier.total_bands": [{"min": -1, "max": None, "label": "低"}]},
             422, "INVALID_SETTING_RANGE", "value_tier.total_bands[0].min", True),
            ({"value_tier.total_bands": [{"min": 0, "max": None, "label": ""}]},
             422, "INVALID_SETTING_FORMAT", "value_tier.total_bands[0].label", True),
            ({"value_tier.total_bands": [{"min": 0, "max": None, "label": "很" * 21}]},
             422, "INVALID_SETTING_FORMAT", "value_tier.total_bands[0].label", True),
        ]

        for values, status, code, field_contains, has_key in cases:
            resp = self._put(values)
            self._assert_error(resp, status, code, field_contains=field_contains, has_key=has_key)
            self.assertEqual(self._settings()["values"], baseline_values, f"非法请求发生部分写入: {values}")
            self.assertEqual(len(self._event_rows()), baseline_events, f"非法请求写事件: {values}")
            self.assertEqual(self.db_count("settings"), baseline_settings_rows, f"非法请求写 settings 表: {values}")

        # 请求结构错误 400
        bad1 = self.api("PUT", "/api/v1/settings", body={"foo": 1})
        self._assert_error(bad1, 400, "BAD_REQUEST", field_contains="values")
        bad2 = self.api("PUT", "/api/v1/settings", body={"values": ["x"]})
        self._assert_error(bad2, 400, "BAD_REQUEST", field_contains="values")
        bad3 = self.api("PUT", "/api/v1/settings", body={"values": None})
        self._assert_error(bad3, 400, "BAD_REQUEST", field_contains="values")

        # 原子性：合法键 + 非法键同批，合法键不得写入
        atomic = self._put({"general.currency": "EUR", "window.default_days": 0})
        self._assert_error(atomic, 422, "INVALID_SETTING_RANGE", field_contains="window.default_days", has_key=True)
        self.assertEqual(self._settings()["values"], baseline_values)
        self.assertEqual(len(self._event_rows()), baseline_events)
        self.assertEqual(self._business_counts(), baseline_business)

        # 只读 rules.enabled 不能通过 PUT 改变，业务数据也未变
        self.assertIs(self._settings()["values"]["rules.enabled"], False)
        self.assertEqual(self._business_counts(), baseline_business)

    def test_put_auth_and_readonly_rules_unchanged_after_failed_writes(self):
        # 无 token / 错误 token 的 PUT 均 401 且不写入
        before = self._settings()["values"]
        before_events = len(self._event_rows())
        no_token = self.api("PUT", "/api/v1/settings", body={"values": {"general.currency": "USD"}}, token=False)
        self.assertEqual(no_token.status, 401, no_token.text)
        bad_token = self.api("PUT", "/api/v1/settings", body={"values": {"general.currency": "USD"}},
                             token=False, headers={"X-AOAS-Token": "WRONG-TOKEN-FOR-T12"})
        self.assertEqual(bad_token.status, 401, bad_token.text)
        self.assertEqual(self._settings()["values"], before)
        self.assertEqual(len(self._event_rows()), before_events)

        # rules 全局开关接口与 setting 接口只读展示保持一致（初始 false；打开后 GET 展示 current=true，PUT 仍拒绝）
        opened = self.api("POST", "/api/v1/rulesets/global-switch", body={"enabled": True})
        self.assertEqual(opened.status, 200, opened.text)
        data = self._settings()
        self.assertIs(data["values"]["rules.enabled"], True)
        self.assertIs(data["rules_global_switch"]["current"], True)
        ro = self._put({"rules.enabled": False})
        self._assert_error(ro, 422, "SETTING_READONLY", field_contains="rules.enabled", has_key=True)
        self.assertIs(self._settings()["values"]["rules.enabled"], True)


if __name__ == "__main__":
    unittest.main(verbosity=2)

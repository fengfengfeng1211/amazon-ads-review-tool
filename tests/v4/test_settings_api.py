# -*- coding: utf-8 -*-
"""T10 · FR-47 设置项管理接口测试（Panshi）。

运行::

    python tests/v4/test_settings_api.py

覆盖：
- GET /api/v1/settings：全部设置值、默认值、中文标签/说明/类型/分组/校验约束、只读规则开关；
- PUT /api/v1/settings：合法部分更新、持久化、重开保留、事务与 settings_update 事件、无变化幂等；
- 非法类型/范围/格式/未知键/只读键/价值分段顺序与边界/产品阶段关系/结构错误 400/422；
- 鉴权 token；更新不触碰范围/快照/重点词/规则集等业务数据。
"""

from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
REPO_ROOT = HERE.parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from conftest import FIXED_NOW, IsolatedAppTestCase, http_request, start_server  # noqa: E402

from aoas_ads.api.app import LocalApplication  # noqa: E402
from aoas_ads.config import DEFAULT_SETTINGS  # noqa: E402
from aoas_ads.db.connection import connect  # noqa: E402
from aoas_ads.db.settings import get_setting  # noqa: E402

CJK_RE = re.compile(r"[\u4e00-\u9fff]")

REQUIRED_KEYS = [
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
    "general.reference_day",
    "general.currency",
    "general.timezone",
    "rules.enabled",
]


class SettingsApiTestCase(IsolatedAppTestCase):
    def setUp(self):
        super().setUp()
        self.app = LocalApplication(self.config, clock=self.clock)
        self.server = start_server(self.app)
        self.addCleanup(self.server.stop)

    def api(self, method, path, *, body=None, token=True, timeout=10.0):
        return http_request(
            self.server.port,
            method,
            path,
            token=self.server.token if token else None,
            body=body,
            timeout=timeout,
        )

    def restart_server(self):
        self.server.stop()
        self.app = LocalApplication(self.config, clock=self.clock)
        self.server = start_server(self.app)
        self.addCleanup(self.server.stop)

    def db_rows(self, sql, params=()):
        conn = connect(self.config.db_path, read_only=True)
        try:
            return [dict(row) for row in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()

    def event_rows(self):
        return self.db_rows("SELECT * FROM event WHERE kind = 'settings_update' ORDER BY at ASC, id ASC")

    def db_settings(self):
        return {
            row["key"]: json.loads(row["value_json"])
            for row in self.db_rows("SELECT key, value_json FROM settings")
        }


class TestSettingsGet(SettingsApiTestCase):
    def test_get_schema_defaults_labels_constraints_and_readonly(self):
        # 鉴权：无 token 401
        unauth = self.api("GET", "/api/v1/settings", token=False)
        self.assertEqual(unauth.status, 401, unauth.text)
        self.assertEqual(unauth.json()["error"]["code"], "UNAUTHORIZED")

        resp = self.api("GET", "/api/v1/settings")
        self.assertEqual(resp.status, 200, resp.text)
        data = resp.json()
        for key in (
            "items",
            "groups",
            "values",
            "defaults",
            "editable_keys",
            "readonly_keys",
            "extra_values",
            "rules_global_switch",
            "meta",
        ):
            self.assertIn(key, data)

        # 当前值/默认值与 config.DEFAULT_SETTINGS 一致（未改已确认默认值）
        self.assertEqual(data["values"], DEFAULT_SETTINGS)
        self.assertEqual(data["defaults"], DEFAULT_SETTINGS)
        self.assertEqual(data["extra_values"], {})

        items = {item["key"]: item for item in data["items"]}
        self.assertEqual(set(items), set(DEFAULT_SETTINGS))
        self.assertEqual(len(data["items"]), len(DEFAULT_SETTINGS))
        for key in REQUIRED_KEYS:
            self.assertIn(key, items)
        self.assertEqual(items["product_code.separator"]["label"], "广告活动名称分隔符")
        self.assertEqual(items["product_phase.new_max_days"]["label"], "新品期天数上限")
        self.assertEqual(items["window.default_days"]["label"], "默认广告窗口天数")
        self.assertEqual(items["rules.enabled"]["label"], "全局规则主开关")

        for key, item in items.items():
            with self.subTest(key=key):
                self.assertEqual(item["value"], DEFAULT_SETTINGS[key])
                self.assertEqual(item["default"], DEFAULT_SETTINGS[key])
                self.assertIsInstance(item["label"], str)
                self.assertTrue(CJK_RE.search(item["label"]), f"{key} label 应为中文")
                self.assertIsInstance(item["description"], str)
                self.assertTrue(len(item["description"]) >= 8)
                self.assertIn(item["type"], ("string", "integer", "boolean", "date", "array"))
                self.assertIn(item["group"], ("general", "product_code", "product_phase", "value_tier", "window", "overview", "rules"))
                self.assertTrue(CJK_RE.search(item["group_label"]))
                self.assertIsInstance(item["constraints"], dict)
                self.assertIsInstance(item["editable"], bool)
                self.assertIsInstance(item["updated_at"], str)

        # 可编辑标记：只有 rules.enabled 只读
        self.assertEqual(data["readonly_keys"], ["rules.enabled"])
        self.assertNotIn("rules.enabled", data["editable_keys"])
        self.assertFalse(items["rules.enabled"]["editable"])
        self.assertTrue(CJK_RE.search(items["rules.enabled"]["readonly_reason"]))
        self.assertEqual(
            data["editable_keys"],
            [key for key in items if key != "rules.enabled"],
        )
        self.assertEqual(data["rules_global_switch"]["key"], "rules.enabled")
        self.assertIs(data["rules_global_switch"]["current"], False)
        self.assertIn("rulesets/global-switch", data["rules_global_switch"]["control_endpoint"])

        # 分组与中文标签、每个键恰好归属一个分组
        group_ids = [g["id"] for g in data["groups"]]
        self.assertEqual(group_ids, ["general", "product_code", "product_phase", "value_tier", "window", "overview", "rules"])
        all_group_keys = []
        for group in data["groups"]:
            self.assertTrue(CJK_RE.search(group["label"]))
            all_group_keys.extend(group["keys"])
            for key in group["keys"]:
                self.assertEqual(items[key]["group"], group["id"])
        self.assertEqual(sorted(all_group_keys), sorted(items.keys()))
        self.assertEqual(len(all_group_keys), len(set(all_group_keys)))

        # 校验约束元数据（供前端渲染/提示）
        self.assertEqual(items["product_phase.new_max_days"]["constraints"]["less_than"], "product_phase.growth_max_days")
        self.assertEqual(items["product_phase.growth_max_days"]["constraints"]["greater_than"], "product_phase.new_max_days")
        self.assertEqual(items["product_phase.new_max_days"]["constraints"]["min"], 1)
        window_c = items["window.default_days"]["constraints"]
        self.assertEqual(window_c["recommended"], [1, 7, 30])
        self.assertEqual((window_c["min"], window_c["max"]), (1, 3650))
        ref_c = items["general.reference_day"]["constraints"]
        self.assertTrue(ref_c["nullable"])
        self.assertEqual(ref_c["format"], "YYYY-MM-DD")
        self.assertTrue(items["general.currency"]["constraints"]["allow_empty"])
        self.assertTrue(items["general.timezone"]["constraints"]["allow_empty"])
        for band_key, limit_field in (
            ("value_tier.rank_bands", "max_position"),
            ("value_tier.aba_bands", "max_rank"),
        ):
            c = items[band_key]["constraints"]
            self.assertIn(limit_field, c["required_fields"])
            self.assertIn("order", c)
            self.assertIn(limit_field, c["item_schema"])
        total_c = items["value_tier.total_bands"]["constraints"]
        self.assertEqual(total_c["required_fields"], ["min", "max", "label"])
        self.assertIn("unique_labels", total_c)
        self.assertEqual(items["rules.enabled"]["constraints"]["readonly_by"], "rules_global_switch")

        # 设置 schema 版本信息
        self.assertEqual(data["meta"]["settings_schema_version"], 1)
        self.assertEqual(data["meta"]["app_version"], self.config.app_version)


class TestSettingsPutValid(SettingsApiTestCase):
    def test_valid_partial_update_persists_event_and_restart(self):
        updates = {
            "product_code.separator": "_",
            "product_code.segment_index": 5,
            "product_code.sku_fallback": False,
            "product_code.sku_prefix_legacy_regex_fallback": False,
            "product_code.legacy_mapping_enabled": True,
            "product_code.n_column_fallback": True,
            "general.reference_day": "2027-01-03",
            "general.currency": "CNY",
            "general.timezone": "Asia/Shanghai",
            "product_phase.new_max_days": 20,
            "product_phase.growth_max_days": 60,
            "value_tier.rank_bands": [
                {"max_position": 10, "coef": 4},
                {"max_position": 40, "coef": 2},
                {"max_position": None, "coef": 1},
            ],
            "value_tier.aba_bands": [
                {"max_rank": 10000, "coef": 4},
                {"max_rank": None, "coef": 1},
            ],
            "value_tier.total_bands": [
                {"min": 4, "max": None, "label": "高"},
                {"min": 2, "max": 3, "label": "中"},
                {"min": 0, "max": 1, "label": "低"},
            ],
            "value_tier.aba_main_max": 500000,
            "window.default_days": 30,
            "overview.compare_day": "2027-01-02",
        }
        resp = self.api("PUT", "/api/v1/settings", body={"values": updates})
        self.assertEqual(resp.status, 200, resp.text)
        data = resp.json()
        self.assertEqual(set(data["updated_keys"]), set(updates.keys()))
        self.assertEqual(data["unchanged_keys"], [])
        self.assertIs(data["no_change"], False)
        self.assertTrue(data["event_id"].startswith("E"))
        self.assertEqual(data["saved_at"], FIXED_NOW)

        for key, value in updates.items():
            self.assertEqual(data["values"][key], value, key)
        # 默认值不被更新污染（仍是 config 中的确认默认值）
        self.assertEqual(data["defaults"], DEFAULT_SETTINGS)
        self.assertEqual(data["values"]["product_code.separator"], "_")
        self.assertEqual(data["defaults"]["product_code.separator"], "-")
        self.assertEqual(data["defaults"]["value_tier.aba_main_max"], 1_000_000)
        self.assertEqual(data["values"]["value_tier.rank_bands"][0], {"max_position": 10, "coef": 4})
        self.assertEqual(data["rules_global_switch"]["current"], False)
        self.assertFalse(data["values"]["rules.enabled"])

        items = {item["key"]: item for item in data["items"]}
        self.assertEqual(items["product_code.separator"]["value"], "_")
        self.assertEqual(items["product_code.separator"]["updated_at"], FIXED_NOW)
        self.assertEqual(items["product_code.separator"]["default"], "-")

        # 数据库持久化：settings 表与 settings_update 事件
        stored = self.db_settings()
        for key, value in updates.items():
            self.assertEqual(stored[key], value, key)
        self.assertEqual(stored["rules.enabled"], False)
        events = self.event_rows()
        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertEqual(event["id"], data["event_id"])
        self.assertEqual(event["kind"], "settings_update")
        self.assertIsNone(event["scope_id"])
        self.assertEqual(event["at"], FIXED_NOW)
        detail = json.loads(event["detail_json"])
        self.assertEqual(detail["source"], "settings_api")
        self.assertEqual(set(detail["keys"]), set(updates.keys()))
        changes_by_key = {c["key"]: c for c in detail["changes"]}
        self.assertEqual(changes_by_key["product_code.separator"]["from"], "-")
        self.assertEqual(changes_by_key["product_code.separator"]["to"], "_")
        self.assertEqual(changes_by_key["product_phase.new_max_days"]["from"], 30)
        self.assertEqual(changes_by_key["product_phase.new_max_days"]["to"], 20)

        # 再次 GET 与重开服务（同一隔离数据目录）后值保留
        get_again = self.api("GET", "/api/v1/settings")
        self.assertEqual(get_again.status, 200)
        self.assertEqual(get_again.json()["values"]["product_code.separator"], "_")
        self.assertEqual(get_again.json()["values"]["product_phase.growth_max_days"], 60)

        self.restart_server()
        restarted = self.api("GET", "/api/v1/settings")
        self.assertEqual(restarted.status, 200)
        restarted_data = restarted.json()
        for key, value in updates.items():
            self.assertEqual(restarted_data["values"][key], value, key)
        # 不因重启重置为默认
        self.assertEqual(restarted_data["defaults"]["product_code.separator"], "-")

    def test_noop_update_is_idempotent_without_event(self):
        # 用与当前默认值相同的值（先把默认 None 以 null 表达）→ no_change
        resp = self.api(
            "PUT",
            "/api/v1/settings",
            body={"values": {"product_code.separator": "-", "product_code.sku_fallback": True, "window.default_days": 1}},
        )
        self.assertEqual(resp.status, 200, resp.text)
        data = resp.json()
        self.assertEqual(data["updated_keys"], [])
        self.assertEqual(set(data["unchanged_keys"]), {"product_code.separator", "product_code.sku_fallback", "window.default_days"})
        self.assertIs(data["no_change"], True)
        self.assertIsNone(data["event_id"])
        self.assertEqual(self.event_rows(), [])
        self.assertEqual(data["values"]["product_code.separator"], "-")

        # 空 values 也不报错，仍为 no-op（200）
        empty = self.api("PUT", "/api/v1/settings", body={"values": {}})
        self.assertEqual(empty.status, 200, empty.text)
        self.assertIs(empty.json()["no_change"], True)
        self.assertEqual(self.event_rows(), [])

    def test_empty_string_and_null_edge_values(self):
        # 先设置非空，再清空/置 null，验证归一化与边界值接受
        first = self.api(
            "PUT",
            "/api/v1/settings",
            body={
                "values": {
                    "general.reference_day": "2027-01-03",
                    "general.currency": "USD",
                    "general.timezone": "UTC",
                    "overview.compare_day": "2027-01-02",
                    "value_tier.aba_main_max": 100,
                    "product_code.segment_index": 20,
                    "window.default_days": 7,
                    "product_phase.new_max_days": 10,
                    "product_phase.growth_max_days": 20,
                }
            },
        )
        self.assertEqual(first.status, 200, first.text)
        self.assertEqual(first.json()["values"]["general.reference_day"], "2027-01-03")

        second = self.api(
            "PUT",
            "/api/v1/settings",
            body={
                "values": {
                    "general.reference_day": "",
                    "general.currency": "",
                    "general.timezone": "",
                    "overview.compare_day": None,
                    "value_tier.aba_main_max": None,
                }
            },
        )
        self.assertEqual(second.status, 200, second.text)
        data = second.json()
        self.assertEqual(
            set(data["updated_keys"]),
            {"general.reference_day", "general.currency", "general.timezone", "overview.compare_day", "value_tier.aba_main_max"},
        )
        self.assertIsNone(data["values"]["general.reference_day"])
        self.assertEqual(data["values"]["general.currency"], "")
        self.assertEqual(data["values"]["general.timezone"], "")
        self.assertIsNone(data["values"]["overview.compare_day"])
        self.assertIsNone(data["values"]["value_tier.aba_main_max"])
        self.assertEqual(len(self.event_rows()), 2)

        # 参照日内空白字符串也可接受并归一化为空
        third = self.api("PUT", "/api/v1/settings", body={"values": {"general.reference_day": " 2027-01-03 "}})
        self.assertEqual(third.status, 200, third.text)
        self.assertEqual(third.json()["values"]["general.reference_day"], "2027-01-03")

    def test_update_does_not_touch_business_data_or_rules_enabled(self):
        conn = connect(self.config.db_path)
        try:
            conn.execute(
                "INSERT INTO scope (id, store, market, product, currency, tz, created_at) VALUES (?,?,?,?,?,?,?)",
                ("S1", "DEMO", "US", "DEMO01", "USD", "Asia/Shanghai", FIXED_NOW),
            )
            conn.execute(
                "INSERT INTO batch (id, kind, file_hash, logical_name, blob_key, imported_at, parser_ver, mapping_json, "
                "state, revoked_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                ("B1", "ads", "hash1", "ads_S1.xlsx", "s1.xlsx", FIXED_NOW, "v4-test", "{}", "active", None),
            )
            conn.execute(
                "INSERT INTO snapshot (id, batch_id, scope_id, series, start_day, end_day, days, observed_at, "
                "attribution, coverage, revision, active) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                ("P1", "B1", "S1", "ads", "2027-01-03", "2027-01-03", 1, None, "7d", "full", 1, 1),
            )
            conn.execute(
                "INSERT INTO tracked (scope_id, term, tag, label, enabled, note, updated_at) VALUES (?,?,?,?,?,?,?)",
                ("S1", "demo term", "重点", "DEMO TERM", 1, "", FIXED_NOW),
            )
            conn.execute(
                "INSERT INTO rule_set (id, owner, ver, created_at, state, rules_json) VALUES (?,?,?,?,?,?)",
                ("RS1", "common", 1, FIXED_NOW, "draft", "{}"),
            )
        finally:
            conn.close()

        tables = ("scope", "batch", "snapshot", "ad_row", "rank_day", "tracked", "rule_set", "review", "export_run", "action")
        before_counts = {t: self.db_rows(f"SELECT COUNT(*) AS n FROM {t}")[0]["n"] for t in tables}
        conn = connect(self.config.db_path, read_only=True)
        try:
            self.assertFalse(get_setting(conn, "rules.enabled"))
        finally:
            conn.close()

        resp = self.api(
            "PUT",
            "/api/v1/settings",
            body={"values": {"product_code.separator": "_", "general.reference_day": "2027-01-03", "product_phase.new_max_days": 10}},
        )
        self.assertEqual(resp.status, 200, resp.text)
        self.assertIn("product_code.separator", resp.json()["updated_keys"])

        after_counts = {t: self.db_rows(f"SELECT COUNT(*) AS n FROM {t}")[0]["n"] for t in tables}
        self.assertEqual(after_counts, before_counts)
        conn = connect(self.config.db_path, read_only=True)
        try:
            self.assertFalse(get_setting(conn, "rules.enabled"))
            self.assertEqual(get_setting(conn, "product_code.separator"), "_")
        finally:
            conn.close()
        # 只新增一条 settings_update 事件，不改其他事件
        events = self.event_rows()
        self.assertEqual(len(events), 1)
        self.assertEqual(json.loads(events[0]["detail_json"])["keys"], ["product_code.separator", "general.reference_day", "product_phase.new_max_days"])


class TestSettingsPutInvalid(SettingsApiTestCase):
    def _assert_error(self, resp, *, status, code, field, value, field_prefix=False, key=None):
        self.assertEqual(resp.status, status, resp.text)
        payload = resp.json()
        self.assertIn("error", payload)
        err = payload["error"]
        self.assertEqual(err.get("code"), code, err)
        self.assertIn("field", err)
        self.assertIn("value", err)
        if field_prefix:
            self.assertTrue(str(err["field"]).startswith(field), err)
        else:
            self.assertEqual(err["field"], field, err)
        self.assertEqual(err["value"], value, err)
        self.assertIsInstance(err.get("message"), str)
        self.assertTrue(CJK_RE.search(err["message"]), err)
        self.assertIsInstance(err.get("hint"), str)
        self.assertTrue(CJK_RE.search(err["hint"]), err)
        self.assertTrue(err.get("trace_id"))
        if key is not None:
            self.assertEqual(err.get("key"), key, err)

    def test_put_rejects_invalid_payloads_without_writes(self):
        baseline = self.db_settings()
        baseline_events = self.event_rows()

        resp = self.api("PUT", "/api/v1/settings", body={"foo": "bar"})
        self._assert_error(resp, status=400, code="BAD_REQUEST", field="values", value=None)

        resp = self.api("PUT", "/api/v1/settings", body={"values": [1, 2]})
        self._assert_error(resp, status=400, code="BAD_REQUEST", field="values", value=[1, 2])

        cases = [
            # name, values, status, code, field, value, field_prefix, key
            ("unknown_key", {"product_code.no_such_key": "x"}, 422, "UNKNOWN_SETTING_KEY", "product_code.no_such_key", "x", False, "product_code.no_such_key"),
            ("readonly_rules_enabled", {"rules.enabled": True}, 422, "SETTING_READONLY", "rules.enabled", True, False, "rules.enabled"),
            ("separator_type", {"product_code.separator": 123}, 422, "INVALID_SETTING_TYPE", "product_code.separator", 123, False, "product_code.separator"),
            ("separator_blank", {"product_code.separator": " "}, 422, "INVALID_SETTING_FORMAT", "product_code.separator", " ", False, "product_code.separator"),
            ("separator_too_long", {"product_code.separator": "123456789"}, 422, "INVALID_SETTING_FORMAT", "product_code.separator", "123456789", False, "product_code.separator"),
            ("segment_index_text", {"product_code.segment_index": "4"}, 422, "INVALID_SETTING_TYPE", "product_code.segment_index", "4", False, "product_code.segment_index"),
            ("segment_index_bool", {"product_code.segment_index": True}, 422, "INVALID_SETTING_TYPE", "product_code.segment_index", True, False, "product_code.segment_index"),
            ("segment_index_low", {"product_code.segment_index": 0}, 422, "INVALID_SETTING_RANGE", "product_code.segment_index", 0, False, "product_code.segment_index"),
            ("segment_index_high", {"product_code.segment_index": 21}, 422, "INVALID_SETTING_RANGE", "product_code.segment_index", 21, False, "product_code.segment_index"),
            ("bool_text", {"product_code.sku_fallback": "false"}, 422, "INVALID_SETTING_TYPE", "product_code.sku_fallback", "false", False, "product_code.sku_fallback"),
            ("ref_day_slash", {"general.reference_day": "2027/01/03"}, 422, "INVALID_SETTING_FORMAT", "general.reference_day", "2027/01/03", False, "general.reference_day"),
            ("ref_day_feb30", {"general.reference_day": "2027-02-30"}, 422, "INVALID_SETTING_FORMAT", "general.reference_day", "2027-02-30", False, "general.reference_day"),
            ("ref_day_int", {"general.reference_day": 20270103}, 422, "INVALID_SETTING_TYPE", "general.reference_day", 20270103, False, "general.reference_day"),
            ("currency_lower", {"general.currency": "usd"}, 422, "INVALID_SETTING_FORMAT", "general.currency", "usd", False, "general.currency"),
            ("currency_short", {"general.currency": "US"}, 422, "INVALID_SETTING_FORMAT", "general.currency", "US", False, "general.currency"),
            ("currency_type", {"general.currency": 123}, 422, "INVALID_SETTING_TYPE", "general.currency", 123, False, "general.currency"),
            ("timezone_space", {"general.timezone": "Asia Shanghai"}, 422, "INVALID_SETTING_FORMAT", "general.timezone", "Asia Shanghai", False, "general.timezone"),
            ("timezone_type", {"general.timezone": 123}, 422, "INVALID_SETTING_TYPE", "general.timezone", 123, False, "general.timezone"),
            ("phase_new_low", {"product_phase.new_max_days": 0}, 422, "INVALID_SETTING_RANGE", "product_phase.new_max_days", 0, False, "product_phase.new_max_days"),
            ("phase_growth_high", {"product_phase.growth_max_days": 3651}, 422, "INVALID_SETTING_RANGE", "product_phase.growth_max_days", 3651, False, "product_phase.growth_max_days"),
            ("phase_new_text", {"product_phase.new_max_days": "30"}, 422, "INVALID_SETTING_TYPE", "product_phase.new_max_days", "30", False, "product_phase.new_max_days"),
            ("phase_relation_new", {"product_phase.new_max_days": 100}, 422, "INVALID_SETTING_RELATION", "product_phase.new_max_days", 100, False, "product_phase.new_max_days"),
            ("phase_relation_growth", {"product_phase.growth_max_days": 20}, 422, "INVALID_SETTING_RELATION", "product_phase.growth_max_days", 20, False, "product_phase.growth_max_days"),
            ("phase_relation_equal", {"product_phase.new_max_days": 100, "product_phase.growth_max_days": 100}, 422, "INVALID_SETTING_RELATION", "product_phase.new_max_days", 100, False, "product_phase.new_max_days"),
            ("window_zero", {"window.default_days": 0}, 422, "INVALID_SETTING_RANGE", "window.default_days", 0, False, "window.default_days"),
            ("window_bool", {"window.default_days": True}, 422, "INVALID_SETTING_TYPE", "window.default_days", True, False, "window.default_days"),
            ("window_text", {"window.default_days": "7"}, 422, "INVALID_SETTING_TYPE", "window.default_days", "7", False, "window.default_days"),
            ("aba_max_negative", {"value_tier.aba_main_max": -1}, 422, "INVALID_SETTING_RANGE", "value_tier.aba_main_max", -1, False, "value_tier.aba_main_max"),
            ("aba_max_text", {"value_tier.aba_main_max": "100"}, 422, "INVALID_SETTING_TYPE", "value_tier.aba_main_max", "100", False, "value_tier.aba_main_max"),
            # 价值分段：类型/字段/顺序/边界
            ("rank_bands_type", {"value_tier.rank_bands": "x"}, 422, "INVALID_SETTING_TYPE", "value_tier.rank_bands", "x", False, "value_tier.rank_bands"),
            ("rank_bands_empty", {"value_tier.rank_bands": []}, 422, "INVALID_SETTING_RANGE", "value_tier.rank_bands", [], False, "value_tier.rank_bands"),
            ("rank_bands_item_type", {"value_tier.rank_bands": ["x"]}, 422, "INVALID_SETTING_TYPE", "value_tier.rank_bands[0]", "x", False, "value_tier.rank_bands"),
            ("rank_bands_missing_coef", {"value_tier.rank_bands": [{"max_position": 5}]}, 422, "INVALID_SETTING_VALUE", "value_tier.rank_bands[0].coef", None, False, "value_tier.rank_bands"),
            ("rank_bands_extra_field", {"value_tier.rank_bands": [{"max_position": 5, "coef": 4, "x": 1}]}, 422, "INVALID_SETTING_VALUE", "value_tier.rank_bands[0].x", 1, False, "value_tier.rank_bands"),
            ("rank_bands_coef_type", {"value_tier.rank_bands": [{"max_position": 5, "coef": "4"}, {"max_position": None, "coef": 1}]}, 422, "INVALID_SETTING_TYPE", "value_tier.rank_bands[0].coef", "4", False, "value_tier.rank_bands"),
            ("rank_bands_coef_range", {"value_tier.rank_bands": [{"max_position": 5, "coef": 101}, {"max_position": None, "coef": 1}]}, 422, "INVALID_SETTING_RANGE", "value_tier.rank_bands[0].coef", 101, False, "value_tier.rank_bands"),
            ("rank_bands_limit_zero", {"value_tier.rank_bands": [{"max_position": 0, "coef": 4}, {"max_position": None, "coef": 1}]}, 422, "INVALID_SETTING_RANGE", "value_tier.rank_bands[0].max_position", 0, False, "value_tier.rank_bands"),
            ("rank_bands_limit_type", {"value_tier.rank_bands": [{"max_position": "5", "coef": 4}]}, 422, "INVALID_SETTING_TYPE", "value_tier.rank_bands[0].max_position", "5", False, "value_tier.rank_bands"),
            ("rank_bands_order", {"value_tier.rank_bands": [{"max_position": 10, "coef": 4}, {"max_position": 5, "coef": 2}, {"max_position": None, "coef": 1}]}, 422, "INVALID_SETTING_BANDS", "value_tier.rank_bands[1].max_position", 5, False, "value_tier.rank_bands"),
            ("rank_bands_null_not_last", {"value_tier.rank_bands": [{"max_position": None, "coef": 4}, {"max_position": 10, "coef": 1}]}, 422, "INVALID_SETTING_BANDS", "value_tier.rank_bands[0].max_position", None, False, "value_tier.rank_bands"),
            ("rank_bands_last_not_null", {"value_tier.rank_bands": [{"max_position": 10, "coef": 4}]}, 422, "INVALID_SETTING_BANDS", "value_tier.rank_bands[0].max_position", 10, False, "value_tier.rank_bands"),
            ("aba_bands_order", {"value_tier.aba_bands": [{"max_rank": 10, "coef": 4}, {"max_rank": 5, "coef": 2}, {"max_rank": None, "coef": 1}]}, 422, "INVALID_SETTING_BANDS", "value_tier.aba_bands[1].max_rank", 5, False, "value_tier.aba_bands"),
            ("total_bands_type", {"value_tier.total_bands": "x"}, 422, "INVALID_SETTING_TYPE", "value_tier.total_bands", "x", False, "value_tier.total_bands"),
            ("total_bands_empty", {"value_tier.total_bands": []}, 422, "INVALID_SETTING_RANGE", "value_tier.total_bands", [], False, "value_tier.total_bands"),
            ("total_bands_missing_label", {"value_tier.total_bands": [{"min": 5, "max": None}]}, 422, "INVALID_SETTING_VALUE", "value_tier.total_bands[0].label", None, False, "value_tier.total_bands"),
            ("total_bands_extra", {"value_tier.total_bands": [{"min": 0, "max": None, "label": "高", "x": 1}]}, 422, "INVALID_SETTING_VALUE", "value_tier.total_bands[0].x", 1, False, "value_tier.total_bands"),
            ("total_bands_label_blank", {"value_tier.total_bands": [{"min": 0, "max": None, "label": " "}]}, 422, "INVALID_SETTING_FORMAT", "value_tier.total_bands[0].label", " ", False, "value_tier.total_bands"),
            ("total_bands_label_type", {"value_tier.total_bands": [{"min": 0, "max": None, "label": 1}]}, 422, "INVALID_SETTING_TYPE", "value_tier.total_bands[0].label", 1, False, "value_tier.total_bands"),
            ("total_bands_label_duplicate", {"value_tier.total_bands": [{"min": 5, "max": None, "label": "高"}, {"min": 0, "max": 4, "label": "高"}]}, 422, "INVALID_SETTING_VALUE", "value_tier.total_bands[1].label", "高", False, "value_tier.total_bands"),
            ("total_bands_max_lt_min", {"value_tier.total_bands": [{"min": 5, "max": 4, "label": "高"}]}, 422, "INVALID_SETTING_BANDS", "value_tier.total_bands[0].max", 4, False, "value_tier.total_bands"),
            ("total_bands_overlap", {"value_tier.total_bands": [{"min": 0, "max": 2, "label": "低"}, {"min": 2, "max": 4, "label": "中"}, {"min": 5, "max": None, "label": "高"}]}, 422, "INVALID_SETTING_BANDS", "value_tier.total_bands[1].min", 2, False, "value_tier.total_bands"),
            ("total_bands_gap", {"value_tier.total_bands": [{"min": 0, "max": 2, "label": "低"}, {"min": 4, "max": 5, "label": "中"}, {"min": 6, "max": None, "label": "高"}]}, 422, "INVALID_SETTING_BANDS", "value_tier.total_bands[1].min", 4, False, "value_tier.total_bands"),
            ("total_bands_no_unbounded", {"value_tier.total_bands": [{"min": 0, "max": 2, "label": "低"}, {"min": 3, "max": 5, "label": "高"}]}, 422, "INVALID_SETTING_BANDS", "value_tier.total_bands[1].max", 5, False, "value_tier.total_bands"),
            ("total_bands_unbounded_not_top", {"value_tier.total_bands": [{"min": 0, "max": None, "label": "低"}, {"min": 1, "max": 2, "label": "中"}]}, 422, "INVALID_SETTING_BANDS", "value_tier.total_bands[0].max", None, False, "value_tier.total_bands"),
            ("total_bands_min_negative", {"value_tier.total_bands": [{"min": -1, "max": None, "label": "高"}]}, 422, "INVALID_SETTING_RANGE", "value_tier.total_bands[0].min", -1, False, "value_tier.total_bands"),
            ("total_bands_min_type", {"value_tier.total_bands": [{"min": "0", "max": None, "label": "高"}]}, 422, "INVALID_SETTING_TYPE", "value_tier.total_bands[0].min", "0", False, "value_tier.total_bands"),
            # 原子性：同一请求一个合法键 + 一个非法键，不得写入合法键
            ("atomic_valid_plus_invalid", {"product_code.separator": "_", "product_code.segment_index": 999}, 422, "INVALID_SETTING_RANGE", "product_code.segment_index", 999, False, "product_code.segment_index"),
        ]

        for name, values, status, code, field, value, field_prefix, key in cases:
            with self.subTest(name=name):
                resp = self.api("PUT", "/api/v1/settings", body={"values": values})
                self._assert_error(
                    resp,
                    status=status,
                    code=code,
                    field=field,
                    value=value,
                    field_prefix=field_prefix,
                    key=key,
                )
                self.assertEqual(self.db_settings(), baseline, f"{name} 不应写入任何设置")
                self.assertEqual(len(self.event_rows()), len(baseline_events), f"{name} 不应产生事件")

        # 最终确认：无新增事件，所有默认值未被污染
        self.assertEqual(self.db_settings(), baseline)
        self.assertEqual(baseline, DEFAULT_SETTINGS)
        self.assertEqual(self.event_rows(), [])


class TestSettingsAuth(SettingsApiTestCase):
    def test_token_required_for_get_and_put(self):
        baseline = self.db_settings()
        get_no = self.api("GET", "/api/v1/settings", token=False)
        self.assertEqual(get_no.status, 401)
        self.assertEqual(get_no.json()["error"]["code"], "UNAUTHORIZED")
        get_wrong = http_request(self.server.port, "GET", "/api/v1/settings", token="wrong-token")
        self.assertEqual(get_wrong.status, 401)

        valid_update = {"values": {"product_code.separator": "_"}}
        put_no = self.api("PUT", "/api/v1/settings", body=valid_update, token=False)
        self.assertEqual(put_no.status, 401)
        put_wrong = http_request(self.server.port, "PUT", "/api/v1/settings", token="wrong-token", body=valid_update)
        self.assertEqual(put_wrong.status, 401)
        self.assertEqual(self.db_settings(), baseline)
        self.assertEqual(self.event_rows(), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)

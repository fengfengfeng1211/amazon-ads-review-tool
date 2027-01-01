# -*- coding: utf-8 -*-
"""T2 批次列表、影响预览、撤销与恢复旧版本、幂等冲突测试。

运行（无需 pytest）::

    python tests/v4/test_batches.py
    python -m unittest discover -s tests/v4 -t tests/v4 -p "test_*.py"
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from test_imports import ImportApiTestCase  # noqa: E402

from fixtures import imports_fixtures as F  # noqa: E402
from fixtures.generator import xlsx_bytes  # noqa: E402


class TestBatches(ImportApiTestCase):
    def keyword_spends(self, entity: str = "关键词"):
        rows = self.db_query(
            "SELECT r.spend_u FROM ad_row r JOIN snapshot sn ON sn.id = r.snap "
            "WHERE sn.active = 1 AND r.entity = ? ORDER BY r.target_id",
            (entity,),
        )
        return [r["spend_u"] for r in rows]

    def test_batch_list_filters_and_serialization(self):
        s1 = xlsx_bytes(F.ads_s1_sheets())
        batch1, _ = self.import_ads("ads_S1.xlsx", s1, "list-b1")
        all_resp = self.api("GET", "/api/v1/batches")
        self.assertEqual(all_resp.status, 200)
        data = all_resp.json()
        self.assertEqual(data["total"], 1)
        item = data["items"][0]
        self.assertEqual(
            set(
                [
                    "id",
                    "kind",
                    "file_name",
                    "file_hash",
                    "imported_at",
                    "state",
                    "row_count",
                    "parser_ver",
                    "mapping_version",
                    "affected_scopes",
                    "snapshots",
                    "duplicate_of",
                    "revoked_at",
                ]
            ).issubset(item.keys()),
            True,
        )
        self.assertEqual(item["imported_at"], self.clock.iso)
        self.assertEqual(item["file_name"], "ads_S1.xlsx")
        self.assertEqual(len(item["file_hash"]), 64)
        self.assertEqual(item["mapping_version"], "headers-v1")
        snap = item["snapshots"][0]
        for key in ("id", "series", "start_day", "end_day", "days", "coverage", "revision", "active"):
            self.assertIn(key, snap)
        self.assertEqual(item["affected_scopes"], [
            {"scope_id": snap["scope_id"], "product": "DEMO01", "store": "DEMO", "market": "US"}
        ])
        # 过滤：kind / product / state
        self.assertEqual(self.api("GET", "/api/v1/batches?kind=ads").json()["total"], 1)
        self.assertEqual(self.api("GET", "/api/v1/batches?kind=sif").json()["total"], 0)
        self.assertEqual(self.api("GET", "/api/v1/batches?product=DEMO01").json()["total"], 1)
        self.assertEqual(self.api("GET", "/api/v1/batches?product=OTHER").json()["total"], 0)
        self.assertEqual(self.api("GET", "/api/v1/batches?state=active").json()["total"], 1)
        self.assertEqual(self.api("GET", "/api/v1/batches?state=revoked").json()["total"], 0)
        self.assertEqual(self.api("GET", "/api/v1/batches?kind=ads&product=DEMO01&state=active").json()["total"], 1)
        # 非法过滤参数 400
        self.assertEqual(self.api("GET", "/api/v1/batches?kind=x").status, 400)
        self.assertEqual(self.api("GET", "/api/v1/batches?state=x").status, 400)
        # 无关预览批次不写入
        preview = self.preview_ok("other.xlsx", xlsx_bytes(F.ads_side_sheets()), kind="ads")
        self.assertEqual(self.api("GET", "/api/v1/batches").json()["total"], 1)
        self.assertIsNotNone(preview["preview_id"])
        # 批次详情中的 mapping 可追溯日期/修正/范围
        detail = self.api("GET", "/api/v1/batches").json()["items"][0]
        self.assertEqual(detail["mapping"]["date_source"], "metadata")
        self.assertEqual(detail["mapping"]["day_range"]["start_day"], "2027-01-03")
        self.assertEqual(detail["mapping"]["target"]["store"], "DEMO")
        self.assertEqual(detail["mapping"]["commit_choice"], "skip")

    def test_impact_and_revoke_restore_T02(self):
        s1 = xlsx_bytes(F.ads_s1_sheets())
        amend = xlsx_bytes(F.ads_s1_sheets(amend=True))
        batch1, _ = self.import_ads("ads_S1.xlsx", s1, "rev-b1")
        self.assertEqual(self.keyword_spends(), [10_000_000, 8_000_000])
        batch2, _ = self.import_ads("ads_S1_amend.xlsx", amend, "rev-b2", choice="override")
        self.assertEqual(self.keyword_spends(), [12_000_000, 8_000_000])
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM ad_row")["n"], 20)  # 旧版行保留

        # 影响预览
        impact_resp = self.api("GET", f"/api/v1/batches/{batch2}/impact")
        self.assertEqual(impact_resp.status, 200)
        impact = impact_resp.json()
        self.assertEqual(impact["batch_id"], batch2)
        self.assertEqual(impact["state"], "active")
        self.assertEqual(len(impact["will_revoke"]), 1)
        will_revoke = impact["will_revoke"][0]
        self.assertEqual((will_revoke["revision"], will_revoke["start_day"], will_revoke["days"]), (2, "2027-01-03", 1))
        self.assertEqual(len(impact["restores"]), 1)
        restore = impact["restores"][0]
        self.assertEqual((restore["revision"], restore["batch_id"], restore["start_day"]), (1, batch1, "2027-01-03"))
        self.assertEqual(impact["affected"]["products"], ["DEMO01"])
        self.assertEqual(impact["affected"]["days"], ["2027-01-03"])
        self.assertEqual(impact["affected"]["exports"], [])
        self.assertEqual(impact["warnings"], [])
        # 原件 blob 撤销前后都保留
        blob2 = self.db_one("SELECT blob_key FROM batch WHERE id = ?", (batch2,))["blob_key"]
        blob1 = self.db_one("SELECT blob_key FROM batch WHERE id = ?", (batch1,))["blob_key"]
        self.assertTrue((self.config.sources_dir / blob2).is_file())

        # 未确认 confirm 不允许撤销
        no_confirm = self.api("POST", f"/api/v1/batches/{batch2}/revoke", body={"idempotency_key": "rv-noconfirm"})
        self.assertEqual(no_confirm.status, 409)
        self.assertEqual(no_confirm.json()["error"]["code"], "CONFIRM_REQUIRED")
        self.assertEqual(self.db_one("SELECT state FROM batch WHERE id = ?", (batch2,))["state"], "active")

        # 撤销：恢复旧版，旧版行保留不删
        revoked = self.api(
            "POST", f"/api/v1/batches/{batch2}/revoke", body={"idempotency_key": "rv-b2", "confirm": True}
        )
        self.assertEqual(revoked.status, 200, revoked.text)
        payload = revoked.json()
        self.assertTrue(payload["revoked"])
        self.assertEqual(payload["batch"]["state"], "revoked")
        self.assertIsNotNone(payload["batch"]["revoked_at"])
        self.assertEqual(len(payload["impact"]["will_revoke"]), 1)
        self.assertEqual(len(payload["impact"]["restores"]), 1)
        self.assertEqual(self.keyword_spends(), [10_000_000, 8_000_000])
        active = self.db_query("SELECT * FROM snapshot WHERE active = 1")
        self.assertEqual(len(active), 1)
        self.assertEqual((active[0]["batch_id"], active[0]["revision"]), (batch1, 1))
        self.assertEqual(self.db_one("SELECT state FROM batch WHERE id = ?", (batch1,))["state"], "active")
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM ad_row")["n"], 20)
        self.assertTrue((self.config.sources_dir / blob2).is_file())
        self.assertTrue((self.config.sources_dir / blob1).is_file())
        # 事件记录
        rev_events = self.db_query("SELECT * FROM event WHERE kind = 'batch_revoke'")
        self.assertEqual(len(rev_events), 1)
        self.assertIsNotNone(rev_events[0]["scope_id"])
        detail = json.loads(rev_events[0]["detail_json"])
        self.assertEqual(detail["batch_id"], batch2)
        self.assertEqual(detail["idempotency_key"], "rv-b2")
        self.assertEqual(len(detail["restored_snapshots"]), 1)

        # 第二次撤销（不同幂等键）409 且不再回退
        again = self.api(
            "POST", f"/api/v1/batches/{batch2}/revoke", body={"idempotency_key": "rv-b2-other", "confirm": True}
        )
        self.assertEqual(again.status, 409)
        self.assertEqual(again.json()["error"]["code"], "batch_already_revoked")
        self.assertEqual(self.keyword_spends(), [10_000_000, 8_000_000])
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM snapshot WHERE active = 1")["n"], 1)
        # 相同幂等键重放：返回首次撤销结果，不再写事件
        replay = self.api(
            "POST", f"/api/v1/batches/{batch2}/revoke", body={"idempotency_key": "rv-b2", "confirm": True}
        )
        self.assertEqual(replay.status, 200)
        self.assertTrue(replay.json()["idempotent"])
        self.assertEqual(replay.json()["batch"]["state"], "revoked")
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM event WHERE kind = 'batch_revoke'")["n"], 1)
        self.assertEqual(self.keyword_spends(), [10_000_000, 8_000_000])
        # 已撤销批次影响预览：空操作 + 提示
        impact_revoked = self.api("GET", f"/api/v1/batches/{batch2}/impact").json()
        self.assertEqual(impact_revoked["state"], "revoked")
        self.assertEqual(impact_revoked["will_revoke"], [])
        self.assertEqual(impact_revoked["restores"], [])
        self.assertIn("BATCH_ALREADY_REVOKED", [w["code"] for w in impact_revoked["warnings"]])
        # 批次列表状态
        self.assertEqual(self.api("GET", "/api/v1/batches?state=revoked").json()["total"], 1)
        self.assertEqual(self.api("GET", "/api/v1/batches?state=active").json()["total"], 1)

    def test_revoke_inactive_historical_batch_does_not_affect_later_active(self):
        s1 = xlsx_bytes(F.ads_s1_sheets())
        amend = xlsx_bytes(F.ads_s1_sheets(amend=True))
        batch1, _ = self.import_ads("ads_S1.xlsx", s1, "hist-b1")
        batch2, _ = self.import_ads("ads_S1_amend.xlsx", amend, "hist-b2", choice="override")
        # 被替代的旧批次为 inactive，新批次 active
        self.assertEqual(self.db_one("SELECT state FROM batch WHERE id = ?", (batch1,))["state"], "inactive")
        self.assertEqual(self.db_one("SELECT state FROM batch WHERE id = ?", (batch2,))["state"], "active")
        # 撤销旧（inactive）批次：不影响更晚有效版本
        impact1 = self.api("GET", f"/api/v1/batches/{batch1}/impact").json()
        self.assertEqual(impact1["will_revoke"], [])
        self.assertEqual(impact1["restores"], [])
        self.assertEqual(impact1["state"], "inactive")
        revoked_old = self.api(
            "POST", f"/api/v1/batches/{batch1}/revoke", body={"idempotency_key": "hist-rv-old", "confirm": True}
        )
        self.assertEqual(revoked_old.status, 200, revoked_old.text)
        self.assertEqual(self.db_one("SELECT state FROM batch WHERE id = ?", (batch1,))["state"], "revoked")
        self.assertEqual(self.db_one("SELECT state FROM batch WHERE id = ?", (batch2,))["state"], "active")
        self.assertEqual(self.keyword_spends(), [12_000_000, 8_000_000])
        active = self.db_one("SELECT * FROM snapshot WHERE active = 1")
        self.assertEqual((active["batch_id"], active["revision"]), (batch2, 2))
        # 再撤销当前生效批次：旧批次已撤销不能恢复 → 该窗口暂无生效快照
        impact2 = self.api("GET", f"/api/v1/batches/{batch2}/impact").json()
        self.assertEqual(len(impact2["will_revoke"]), 1)
        self.assertEqual(impact2["restores"], [])
        self.assertIn("NO_PREVIOUS_VERSION", [w["code"] for w in impact2["warnings"]])
        revoked_new = self.api(
            "POST", f"/api/v1/batches/{batch2}/revoke", body={"idempotency_key": "hist-rv-new", "confirm": True}
        )
        self.assertEqual(revoked_new.status, 200)
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM snapshot WHERE active = 1")["n"], 0)
        self.assertEqual(self.keyword_spends(), [])
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM ad_row")["n"], 20)  # 历史行仍保留不删

    def test_save_inactive_never_auto_activated_on_restore(self):
        s1 = xlsx_bytes(F.ads_s1_sheets())
        batch1, _ = self.import_ads("ads_S1.xlsx", s1, "inact-b1")
        preview2 = self.preview_ok("ads_S1.xlsx", s1, kind="ads")
        inactive_job = self.confirm_ok(preview2["preview_id"], preview2["revision"], "inact-b2", "save_inactive")
        batch2 = inactive_job["result_id"]
        self.assertEqual(self.db_one("SELECT state FROM batch WHERE id = ?", (batch2,))["state"], "inactive")
        # 撤销当前生效的 batch1：另存的 batch2 从未生效，不得被自动启用
        impact = self.api("GET", f"/api/v1/batches/{batch1}/impact").json()
        self.assertEqual(impact["restores"], [])
        self.assertIn("NO_PREVIOUS_VERSION", [w["code"] for w in impact["warnings"]])
        revoked = self.api(
            "POST", f"/api/v1/batches/{batch1}/revoke", body={"idempotency_key": "inact-rv-b1", "confirm": True}
        )
        self.assertEqual(revoked.status, 200)
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM snapshot WHERE active = 1")["n"], 0)
        self.assertEqual(self.db_one("SELECT state FROM batch WHERE id = ?", (batch2,))["state"], "inactive")
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM snapshot WHERE batch_id = ? AND active = 0", (batch2,))["n"], 1)
        # 之后显式覆盖确认 batch2 同窗口（重新预览同文件→save_inactive 转 override）才能恢复生效
        preview3 = self.preview_ok("ads_S1.xlsx", s1, kind="ads")
        self.assertTrue(preview3["duplicate"]["same_window_exists"])
        job3 = self.confirm_ok(preview3["preview_id"], preview3["revision"], "inact-b3", "override")
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM snapshot WHERE active = 1")["n"], 1)
        new_active = self.db_one("SELECT * FROM snapshot WHERE active = 1")
        self.assertEqual(new_active["batch_id"], job3["result_id"])
        self.assertEqual(new_active["revision"], 3)  # rev1 生效 → rev2 另存非生效 → rev3 覆盖生效

    def test_revoke_multi_product_requires_impact_and_revokes_all(self):
        data = xlsx_bytes(F.ads_scope_isolation_sheets())
        batch_id, _ = self.import_ads("ads_scope.xlsx", data, "multi-b1")
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM snapshot WHERE active = 1")["n"], 3)
        impact = self.api("GET", f"/api/v1/batches/{batch_id}/impact").json()
        self.assertEqual(len(impact["will_revoke"]), 3)
        self.assertEqual(impact["restores"], [])
        self.assertEqual(impact["affected"]["products"], ["DEMO01", "DEMO02", "未识别"])
        self.assertIn("MULTI_PRODUCT_REVOKE", [w["code"] for w in impact["warnings"]])
        self.assertIn("NO_PREVIOUS_VERSION", [w["code"] for w in impact["warnings"]])
        revoked = self.api(
            "POST", f"/api/v1/batches/{batch_id}/revoke", body={"idempotency_key": "multi-rv", "confirm": True}
        )
        self.assertEqual(revoked.status, 200, revoked.text)
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM snapshot WHERE active = 1")["n"], 0)
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM snapshot WHERE active = 0 AND batch_id = ?", (batch_id,))["n"], 3)
        # 每个受影响范围一条撤销事件（scope_id 非空）
        events = self.db_query("SELECT * FROM event WHERE kind = 'batch_revoke'")
        self.assertEqual(len(events), 3)
        self.assertTrue(all(e["scope_id"] for e in events))
        self.assertEqual(self.db_one("SELECT state FROM batch WHERE id = ?", (batch_id,))["state"], "revoked")
        # 历史行保留
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM ad_row")["n"], 25)

    def test_revoke_sif_restores_previous_day_value(self):
        history = xlsx_bytes(F.sif_history_sheets())
        batch1, _ = self.import_sif("sif_history_7d.xlsx", history, "sif-b1")
        fix_job = self.import_sif("sif_2027-01-03_fix.xlsx", xlsx_bytes(F.sif_fix_0103_sheets()), "sif-b2", choice="override")
        batch2 = fix_job[0]
        impact = self.api("GET", f"/api/v1/batches/{batch2}/impact").json()
        self.assertEqual(len(impact["will_revoke"]), 1)
        self.assertEqual((impact["will_revoke"][0]["revision"], impact["will_revoke"][0]["start_day"]), (2, "2027-01-03"))
        self.assertEqual(len(impact["restores"]), 1)
        self.assertEqual(impact["restores"][0]["batch_id"], batch1)
        pos = self.db_one(
            "SELECT rd.position FROM rank_day rd JOIN snapshot sn ON sn.id = rd.snap "
            "WHERE sn.active = 1 AND sn.start_day = '2027-01-03' AND rd.term = 'demo term' AND rd.variant = ?",
            (F.SIF_DEMO_VARIANT,),
        )
        self.assertEqual(pos["position"], 16)
        revoked = self.api(
            "POST", f"/api/v1/batches/{batch2}/revoke", body={"idempotency_key": "sif-b2-rv", "confirm": True}
        )
        self.assertEqual(revoked.status, 200, revoked.text)
        restored_pos = self.db_one(
            "SELECT rd.position FROM rank_day rd JOIN snapshot sn ON sn.id = rd.snap "
            "WHERE sn.active = 1 AND sn.start_day = '2027-01-03' AND rd.term = 'demo term' AND rd.variant = ?",
            (F.SIF_DEMO_VARIANT,),
        )
        self.assertEqual(restored_pos["position"], 18)
        self.assertEqual(self.db_one("SELECT state FROM batch WHERE id = ?", (batch1,))["state"], "active")
        self.assertEqual(self.db_one("SELECT state FROM batch WHERE id = ?", (batch2,))["state"], "revoked")
        # 其它日期快照不受影响
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM snapshot WHERE active = 1 AND series = 'sif'")["n"], 6)

    def test_revoke_unknown_batch_and_validation(self):
        impact_404 = self.api("GET", "/api/v1/batches/B-NOPE/impact")
        self.assertEqual(impact_404.status, 404)
        self.assertEqual(impact_404.json()["error"]["code"], "BATCH_NOT_FOUND")
        revoke_404 = self.api(
            "POST", "/api/v1/batches/B-NOPE/revoke", body={"idempotency_key": "x", "confirm": True}
        )
        self.assertEqual(revoke_404.status, 404)
        batch_id, _ = self.import_ads("ads_S1.xlsx", xlsx_bytes(F.ads_s1_sheets()), "val-b1")
        # 缺少 confirm=true
        missing = self.api("POST", f"/api/v1/batches/{batch_id}/revoke", body={"idempotency_key": "x"})
        self.assertEqual(missing.status, 409)
        self.assertEqual(missing.json()["error"]["code"], "CONFIRM_REQUIRED")
        self.assertEqual(self.db_one("SELECT state FROM batch WHERE id = ?", (batch_id,))["state"], "active")


if __name__ == "__main__":
    unittest.main(verbosity=2)

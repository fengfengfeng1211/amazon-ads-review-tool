# -*- coding: utf-8 -*-
"""T6 第二阶段测试：执行回检、证据撤销重算与低质量证据不覆盖（T13）。

运行（无需 pytest）::

    python tests/v4/test_checks.py
"""

from __future__ import annotations

import sys
import unittest
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
REPO_ROOT = HERE.parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from fixtures import imports_fixtures as F  # noqa: E402
from test_review_export import ReviewExportBase  # noqa: E402
from aoas_ads.db.connection import connect  # noqa: E402

SUBMIT_AT = "2027-01-04T10:00:00+08:00"


class ChecksBase(ReviewExportBase):
    def setUp(self):
        super().setUp()
        self.import_ads("ads_S1.xlsx", F.ads_s1_xlsx(), "t13-ads")
        self.published_r1()
        self.scope = self.scope_id()
        self._snap_counter = 0

    def db_exec(self, sql, params=()):
        conn = connect(self.config.db_path)
        try:
            conn.execute(sql, params)
        finally:
            conn.close()

    def add_evidence_snapshot(
        self,
        day,
        observed_at,
        *,
        bid_u=900_000,
        state="已启用",
        target_id="00101",
        include_row=True,
        entity="关键词",
        campaign_id="C1",
        group_id="G1",
        match_type="精准",
        term="demo term",
    ):
        self._snap_counter += 1
        batch_id = "BCHK" + uuid.uuid4().hex[:10].upper()
        snap_id = "PCHK%04d" % self._snap_counter
        now = self.clock()
        self.db_exec(
            "INSERT INTO batch (id, kind, file_hash, logical_name, blob_key, imported_at, parser_ver, mapping_json, state, revoked_at, row_count, duplicate_of, idempotency_key) "
            "VALUES (?, 'ads', ?, ?, ?, ?, 'seed', '{}', 'active', NULL, 0, NULL, NULL)",
            (batch_id, "hash_" + batch_id, f"seed_{day}.xlsx", "seed.xlsx", now),
        )
        self.db_exec(
            "INSERT INTO snapshot (id, batch_id, scope_id, series, start_day, end_day, days, observed_at, attribution, coverage, revision, active, created_at) "
            "VALUES (?, ?, ?, 'ads', ?, ?, 1, ?, '7d', 'full', 1, 0, ?)",
            (snap_id, batch_id, self.scope, day, day, observed_at, now),
        )
        if include_row:
            self.db_exec(
                "INSERT INTO ad_row (id, snap, src_row, entity, campaign_id, campaign_name, group_id, group_name, target_id, target_name, "
                "sku, sku_list_json, asin, raw_term, term, match_type, target_kind, state, bid_u, impressions, clicks, spend_u, sales_u, orders, raw_json) "
                "VALUES (?, ?, 1, ?, ?, 'C1', ?, 'G1', ?, ?, NULL, NULL, NULL, ?, ?, ?, NULL, ?, ?, 1000, 20, 10000000, 10000000, 2, '{}')",
                (
                    "RCHK" + uuid.uuid4().hex[:10].upper(),
                    snap_id,
                    entity,
                    campaign_id,
                    group_id,
                    target_id,
                    term,
                    term,
                    term,
                    match_type,
                    state,
                    bid_u,
                ),
            )
        return snap_id

    def prepare_export(self, *, action=None, target_id="00101", key="k-t13"):
        review = self.create_review()
        review_id = review["review_id"]
        rows = self.rows_by_target(review)
        row = rows[target_id]
        patch = {"row_id": row["row_id"], "selected": True}
        if action:
            patch["action"] = action
        patched = self.patch_rows(review_id, 1, [patch])
        self.assertEqual(patched.status, 200, patched.text)
        p = self.preview(review_id).json()
        _resp, job = self.export_and_wait(review_id, p["digest"], key)
        self.assertEqual(job["state"], "ready", job.get("error"))
        export_id = job["result_id"]
        sub = self.api("POST", f"/api/v1/exports/{export_id}/submit", body={"note": "已人工提交", "submitted_at": SUBMIT_AT})
        self.assertEqual(sub.status, 200, sub.text)
        detail = self.api("GET", f"/api/v1/exports/{export_id}").json()
        return export_id, detail["actions"][0]["action_id"]

    def checks(self, export_id):
        resp = self.api("GET", f"/api/v1/exports/{export_id}/checks")
        self.assertEqual(resp.status, 200, resp.text)
        return resp.json()


class TestT13ExecutionChecks(ChecksBase):
    def test_T13_evidence_sequence_revoke_and_low_quality_not_override(self):
        export_id, action_id = self.prepare_export()
        initial = self.checks(export_id)
        self.assertEqual(initial["reference_time"], SUBMIT_AT)
        self.assertEqual(initial["reference_time_source"], "submitted_at")
        self.assertEqual(initial["summary"]["unverified"], 1)
        self.assertEqual(initial["items"][0]["observation"]["status"], "unverified")
        self.assertEqual(initial["export_status"], "generated")
        self.assertTrue(initial["submit"]["submitted"])
        self.assertNotEqual(initial["export_status"], initial["items"][0]["observation"]["status_label"])

        # S2：晚于参考时点，竞价 0.90 → 已匹配
        s2 = self.add_evidence_snapshot("2027-01-04", "2027-01-04T12:00:00+08:00", bid_u=900_000)
        c2 = self.checks(export_id)
        self.assertEqual(c2["summary"]["matched"], 1)
        item = c2["items"][0]
        self.assertEqual(item["observation"]["status"], "matched")
        self.assertEqual(item["observation"]["status_label"], "已匹配")
        self.assertEqual(item["observation"]["observed"], 900_000)
        self.assertEqual(item["observation"]["observed_at"], "2027-01-04T12:00:00+08:00")
        self.assertEqual(item["field"], "bid_u")
        self.assertEqual(item["before"], 1_000_000)
        self.assertEqual(item["expected"], 900_000)
        self.assertEqual(item["observation"]["reasons"], [])

        # S3：更晚，仍为原值 1.00 → 仍为原值（最新可靠观察）
        s3 = self.add_evidence_snapshot("2027-01-05", "2027-01-05T12:00:00+08:00", bid_u=1_000_000)
        c3 = self.checks(export_id)
        self.assertEqual(c3["summary"]["unchanged"], 1)
        item3 = c3["items"][0]
        self.assertEqual(item3["observation"]["status"], "unchanged")
        self.assertEqual(item3["observation"]["status_label"], "仍为原值")
        self.assertEqual(item3["observation"]["observed"], 1_000_000)
        self.assertEqual(len([e for e in item3["evidence"] if e["valid"]]), 2)
        self.assertIn("未观察到变化", item3["observation"]["note"])

        # S4：更晚，第三种值 0.85 → 不一致
        s4 = self.add_evidence_snapshot("2027-01-06", "2027-01-06T12:00:00+08:00", bid_u=850_000)
        c4 = self.checks(export_id)
        self.assertEqual(c4["summary"]["inconsistent"], 1)
        item4 = c4["items"][0]
        self.assertEqual(item4["observation"]["status"], "inconsistent")
        self.assertEqual(item4["observation"]["observed"], 850_000)
        self.assertEqual(item4["observation"]["reasons"], [])
        self.assertIn("不一致", item4["observation"]["note"])

        # 未知采集时点（observed_at 为空）不进入自动证据，不覆盖最新可靠观察
        self.add_evidence_snapshot("2027-01-07", None, bid_u=900_000)
        # 缺行样本（晚于参考时点但无唯一匹配目标）→ 待核验证据；不覆盖最新可靠观察
        missing = self.add_evidence_snapshot("2027-01-08", "2027-01-08T12:00:00+08:00", include_row=False)
        # 早于参考时点的快照不作为证据（独立日期避免与基准快照唯一键冲突）
        self.add_evidence_snapshot("2027-01-02", "2027-01-03T10:00:00+08:00", bid_u=900_000)
        c5 = self.checks(export_id)
        self.assertEqual(c5["summary"]["inconsistent"], 1)
        self.assertEqual(c5["items"][0]["observation"]["observed"], 850_000)
        self.assertEqual(c5["items"][0]["observation"]["observed_at"], "2027-01-06T12:00:00+08:00")
        missing_items = [e for e in c5["items"][0]["evidence"] if e.get("snapshot_id") == missing]
        self.assertEqual(len(missing_items), 1)
        self.assertFalse(missing_items[0]["valid"])
        self.assertEqual(missing_items[0]["reason"], "missing_target")
        # 历史证据可追溯（valid + invalid 均列出，含各自快照）
        all_snaps = {e["snapshot_id"] for e in c5["items"][0]["evidence"]}
        self.assertIn(s2, all_snaps)
        self.assertIn(s3, all_snaps)
        self.assertIn(s4, all_snaps)

        # 撤销 S4 证据 → 重算最新可靠观察为 S3（仍为原值）
        rev4 = self.api("POST", f"/api/v1/exports/{export_id}/checks/evidence/snap:{s4}/revoke", body={})
        self.assertEqual(rev4.status, 200, rev4.text)
        self.assertTrue(rev4.json()["revoked"])
        c6 = self.checks(export_id)
        self.assertEqual(c6["summary"]["unchanged"], 1)
        self.assertEqual(c6["items"][0]["observation"]["observed"], 1_000_000)
        self.assertEqual(c6["items"][0]["observation"]["observed_at"], "2027-01-05T12:00:00+08:00")
        revoked_entry = [e for e in c6["items"][0]["evidence"] if e.get("snapshot_id") == s4][0]
        self.assertTrue(revoked_entry["revoked"])
        self.assertEqual(revoked_entry["reason"], "evidence_revoked")
        # 重复撤销同一证据幂等
        rev4b = self.api("POST", f"/api/v1/exports/{export_id}/checks/evidence/snap:{s4}/revoke", body={})
        self.assertEqual(rev4b.status, 200)
        self.assertTrue(rev4b.json().get("already_revoked"))

        # 撤销 S3 → 回退到 S2（已匹配）
        rev3 = self.api("POST", f"/api/v1/exports/{export_id}/checks/evidence/snap:{s3}/revoke", body={})
        self.assertEqual(rev3.status, 200)
        c7 = self.checks(export_id)
        self.assertEqual(c7["summary"]["matched"], 1)
        self.assertEqual(c7["items"][0]["observation"]["observed"], 900_000)
        self.assertEqual(c7["items"][0]["observation"]["observed_at"], "2027-01-04T12:00:00+08:00")

        # 撤销 S2 → 无可靠证据 → 待核验（不能判未执行）
        rev2 = self.api("POST", f"/api/v1/exports/{export_id}/checks/evidence/snap:{s2}/revoke", body={})
        self.assertEqual(rev2.status, 200)
        c8 = self.checks(export_id)
        self.assertEqual(c8["summary"]["unverified"], 1)
        obs8 = c8["items"][0]["observation"]
        self.assertEqual(obs8["status"], "unverified")
        self.assertIn("evidence_revoked", obs8["reasons"])
        self.assertIn("待核验", obs8["note"])
        self.assertIn("不能判未执行", obs8["note"])

    def test_T13_explicit_evidence_unknown_time_and_revoke_recompute(self):
        export_id, action_id = self.prepare_export(key="k-t13-explicit")
        # 采集时点未知的快照（observed_at 为空）
        unknown_snap = self.add_evidence_snapshot("2027-01-09", None, bid_u=900_000)
        # 显式记录证据但未提供 observed_at → 待核验 missing_collection_time
        rec = self.api(
            "POST",
            f"/api/v1/exports/{export_id}/checks/evidence",
            body={"action_id": action_id, "snapshot_id": unknown_snap, "note": "未知采集时点样本"},
        )
        self.assertEqual(rec.status, 200, rec.text)
        event_id = rec.json()["event_id"]
        self.assertEqual(rec.json()["evidence_id"], event_id)
        c1 = self.checks(export_id)
        self.assertEqual(c1["summary"]["unverified"], 1)
        obs = c1["items"][0]["observation"]
        self.assertIn("missing_collection_time", obs["reasons"])
        entry = [e for e in c1["items"][0]["evidence"] if e["evidence_id"] == event_id][0]
        self.assertFalse(entry["valid"])
        self.assertEqual(entry["reason"], "missing_collection_time")

        # 显式提供晚于参考时点的采集时点 → 已匹配
        rec2 = self.api(
            "POST",
            f"/api/v1/exports/{export_id}/checks/evidence",
            body={"action_id": action_id, "snapshot_id": unknown_snap, "observed_at": "2027-01-10T10:00:00+08:00"},
        )
        self.assertEqual(rec2.status, 200, rec2.text)
        event2 = rec2.json()["event_id"]
        c2 = self.checks(export_id)
        self.assertEqual(c2["summary"]["matched"], 1)
        self.assertEqual(c2["items"][0]["observation"]["observed"], 900_000)
        self.assertEqual(c2["items"][0]["observation"]["observed_at"], "2027-01-10T10:00:00+08:00")

        # 显式提供早于参考时点的采集时点 → 忽略（不参与判断）
        rec3 = self.api(
            "POST",
            f"/api/v1/exports/{export_id}/checks/evidence",
            body={"action_id": action_id, "snapshot_id": unknown_snap, "observed_at": "2027-01-03T09:00:00+08:00"},
        )
        self.assertEqual(rec3.status, 200)
        c3 = self.checks(export_id)
        before_ref = [e for e in c3["items"][0]["evidence"] if e["evidence_id"] == rec3.json()["event_id"]][0]
        self.assertFalse(before_ref["valid"])
        self.assertEqual(before_ref["reason"], "before_reference_time")

        # 撤销显式证据事件 → 重算回待核验
        rev = self.api("POST", f"/api/v1/exports/{export_id}/checks/evidence/{event2}/revoke", body={})
        self.assertEqual(rev.status, 200, rev.text)
        c4 = self.checks(export_id)
        self.assertEqual(c4["summary"]["unverified"], 1)
        revoked = [e for e in c4["items"][0]["evidence"] if e["evidence_id"] == event2][0]
        self.assertTrue(revoked["revoked"])
        self.assertEqual(revoked["reason"], "evidence_revoked")

        # 证据错误校验：不属于本导出的动作、跨范围快照、缺 observed_at 格式
        bad_action = self.api(
            "POST",
            f"/api/v1/exports/{export_id}/checks/evidence",
            body={"action_id": "AC-NOT-EXIST", "snapshot_id": unknown_snap, "observed_at": "2027-01-10T10:00:00+08:00"},
        )
        self.assertEqual(bad_action.status, 422)
        self.assertEqual(bad_action.json()["error"]["code"], "ACTION_NOT_IN_EXPORT")
        other_scope_snap = self.add_evidence_snapshot("2027-01-11", "2027-01-11T10:00:00+08:00")
        # 构造另一范围快照：直接改 scope 指向新范围会破坏外键；改为新建范围与快照
        self.db_exec(
            "INSERT OR IGNORE INTO scope (id, store, market, product, currency, tz, created_at) VALUES ('S_OTHER', 'DEMO', 'US', 'OTHER01', 'USD', 'Asia/Shanghai', ?)",
            (self.clock(),),
        )
        batch_id = "BOTH" + uuid.uuid4().hex[:8].upper()
        self.db_exec(
            "INSERT INTO batch (id, kind, file_hash, logical_name, blob_key, imported_at, parser_ver, mapping_json, state, revoked_at, row_count, duplicate_of, idempotency_key) "
            "VALUES (?, 'ads', ?, 'other.xlsx', 'other.xlsx', ?, 'seed', '{}', 'active', NULL, 0, NULL, NULL)",
            (batch_id, "hash_" + batch_id, self.clock()),
        )
        self.db_exec(
            "INSERT INTO snapshot (id, batch_id, scope_id, series, start_day, end_day, days, observed_at, attribution, coverage, revision, active, created_at) "
            "VALUES ('POTHER', ?, 'S_OTHER', 'ads', '2027-01-12', '2027-01-12', 1, '2027-01-12T10:00:00+08:00', '7d', 'full', 1, 0, ?)",
            (batch_id, self.clock()),
        )
        cross = self.api(
            "POST",
            f"/api/v1/exports/{export_id}/checks/evidence",
            body={"action_id": action_id, "snapshot_id": "POTHER", "observed_at": "2027-01-12T10:00:00+08:00"},
        )
        self.assertEqual(cross.status, 422)
        self.assertEqual(cross.json()["error"]["code"], "EVIDENCE_SCOPE_MISMATCH")
        bad_time = self.api(
            "POST",
            f"/api/v1/exports/{export_id}/checks/evidence",
            body={"action_id": action_id, "snapshot_id": unknown_snap, "observed_at": "not-a-time"},
        )
        self.assertEqual(bad_time.status, 400)
        self.assertEqual(bad_time.json()["error"]["code"], "INVALID_TIMESTAMP")

    def test_T13_pause_state_check_matched_unchanged(self):
        # 暂停 A2：新证据状态 已暂停 → 已匹配；已启用 → 仍为原值；其他状态 → 不一致
        export_id, action_id = self.prepare_export(action="暂停", target_id="00102", key="k-t13-pause")
        c0 = self.checks(export_id)
        self.assertEqual(c0["items"][0]["field"], "state")
        self.assertEqual(c0["items"][0]["before"], "已启用")
        self.assertEqual(c0["items"][0]["expected"], "已暂停")
        self.assertEqual(c0["summary"]["unverified"], 1)

        snap_paused = self.add_evidence_snapshot(
            "2027-01-04", "2027-01-04T12:00:00+08:00", target_id="00102", state="已暂停", bid_u=800_000, campaign_id="C2", group_id="G2", term="DEMO TERM", match_type="广泛"
        )
        c1 = self.checks(export_id)
        self.assertEqual(c1["summary"]["matched"], 1)
        self.assertEqual(c1["items"][0]["observation"]["observed"], "已暂停")

        snap_orig = self.add_evidence_snapshot(
            "2027-01-05", "2027-01-05T12:00:00+08:00", target_id="00102", state="已启用", bid_u=800_000, campaign_id="C2", group_id="G2", term="DEMO TERM", match_type="广泛"
        )
        c2 = self.checks(export_id)
        self.assertEqual(c2["summary"]["unchanged"], 1)
        self.assertEqual(c2["items"][0]["observation"]["observed"], "已启用")

        snap_other = self.add_evidence_snapshot(
            "2027-01-06", "2027-01-06T12:00:00+08:00", target_id="00102", state="已归档", bid_u=800_000, campaign_id="C2", group_id="G2", term="DEMO TERM", match_type="广泛"
        )
        c3 = self.checks(export_id)
        self.assertEqual(c3["summary"]["inconsistent"], 1)
        self.assertEqual(c3["items"][0]["observation"]["observed"], "已归档")
        # 撤销最近证据 → 回到上一条（仍为原值）
        self.api("POST", f"/api/v1/exports/{export_id}/checks/evidence/snap:{snap_other}/revoke", body={})
        c4 = self.checks(export_id)
        self.assertEqual(c4["summary"]["unchanged"], 1)
        self.assertEqual(c4["items"][0]["observation"]["observed_at"], "2027-01-05T12:00:00+08:00")


if __name__ == "__main__":
    unittest.main(verbosity=2)

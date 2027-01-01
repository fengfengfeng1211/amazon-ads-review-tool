# -*- coding: utf-8 -*-
"""T8 独立验收：执行回检证据状态、低质量证据不覆盖、撤销即时重算、提交/导出/观察独立、后续导出提示。"""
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
import phase2_support as P  # noqa: E402


def key(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


class TestChecksAcceptance(AcceptanceServerCase):
    def _prepare_export(self, *, action: str = "lower_bid", target: str = "00101", key_prefix: str = "chk",
                        submit_at: str = "2027-01-03T12:00:00+08:00"):
        self.import_file("ads_S1.xlsx", F.ads_s1_xlsx(), kind="ads", key=key("base-ads"))
        scope_id = self.scope("DEMO01")["scope_id"]
        P.r1_published(self.server.port, self.server.token)
        rv = P.create_review(self.server.port, self.server.token, scope_id).json()
        rid = rv["review_id"]
        row = [r for r in rv["rows"] if str(r["target_id"]) == target][0]
        patch_body = {"row_id": row["row_id"], "selected": True}
        if action == "pause":
            patch_body["action"] = "暂停"
        p = P.patch_rows(self.server.port, self.server.token, rid, 1, [patch_body])
        self.assertEqual(p.status, 200, p.text)
        prev = P.preview_review(self.server.port, self.server.token, rid).json()
        self.assertTrue(prev["can_export"], prev)
        _, job = P.export_and_wait(self.server.port, self.server.token, rid, prev["digest"], key=key(key_prefix))
        self.assertEqual(job["state"], "ready", job.get("error"))
        export_id = job["result_id"]
        det = P.export_detail(self.server.port, self.server.token, export_id).json()
        action_id = det["actions"][0]["action_id"]
        sub = P.submit_export(self.server.port, self.server.token, export_id,
                              {"note": "T8 回检基准", "submitted_at": submit_at})
        self.assertEqual(sub.status, 200, sub.text)
        return {"export_id": export_id, "action_id": action_id, "review_id": rid, "scope_id": scope_id, "digest": prev["digest"]}

    def _add_evidence_snapshot(self, day: str, observed_at, *, bid: str = "0.90", keyword_id: str = "00101",
                               campaign_id: str = "C1", group_id: str = "G1", term: str = "demo term",
                               match_type: str = "精准", state: str = "已启用"):
        res = self.import_file(f"ads_{day}.xlsx", P.simple_keyword_ads(
            day, bid, campaign_id=campaign_id, group_id=group_id, keyword_id=keyword_id,
            term=term, match_type=match_type, state=state), kind="ads", key=key("ev-" + day))
        snap_id = P.set_snapshot_observed_at_by_batch(self.config.db_path, res["batch_id"], observed_at)
        return snap_id

    def test_T13_status_sequence_low_quality_revoke_explicit_and_later_exports(self):
        ctx = self._prepare_export(key_prefix="t13")
        eid, aid, ref = ctx["export_id"], ctx["action_id"], "2027-01-03T12:00:00+08:00"

        # 初始无证据：待核验；导出/提交/观察三者独立
        c0 = P.checks(self.server.port, self.server.token, eid).json()
        self.assertEqual(c0["reference_time"], ref)
        self.assertEqual(c0["reference_time_source"], "submitted_at")
        self.assertEqual(c0["export_status"], "generated")
        self.assertTrue(c0["submit"]["submitted"])
        self.assertEqual(c0["summary"]["unverified"], 1)
        item0 = c0["items"][0]
        self.assertEqual((item0["field"], item0["before"], item0["expected"]), ("bid_u", 1_000_000, 900_000))
        self.assertEqual(item0["observation"]["status"], "unverified")
        self.assertIn("不能判未执行", item0["observation"]["note"])

        # S2 晚于参考时点、竞价 0.90 → 已匹配
        s2 = self._add_evidence_snapshot("2027-01-04", "2027-01-04T12:00:00+08:00", bid="0.90")
        c2 = P.checks(self.server.port, self.server.token, eid).json()
        self.assertEqual(c2["summary"]["matched"], 1)
        item = c2["items"][0]
        self.assertEqual(item["observation"]["status"], "matched")
        self.assertEqual(item["observation"]["status_label"], "已匹配")
        self.assertEqual(item["observation"]["observed"], 900_000)
        self.assertEqual(item["observation"]["observed_at"], "2027-01-04T12:00:00+08:00")
        self.assertEqual(item["observation"]["reasons"], [])

        # S3 更晚仍为原值 1.00 → 仍为原值（最新可靠观察）
        s3 = self._add_evidence_snapshot("2027-01-05", "2027-01-05T12:00:00+08:00", bid="1.00")
        c3 = P.checks(self.server.port, self.server.token, eid).json()
        self.assertEqual(c3["summary"]["unchanged"], 1)
        self.assertEqual(c3["items"][0]["observation"]["status_label"], "仍为原值")
        self.assertEqual(c3["items"][0]["observation"]["observed"], 1_000_000)
        self.assertIn("未观察到变化", c3["items"][0]["observation"]["note"])

        # S4 更晚第三种值 0.85 → 不一致
        s4 = self._add_evidence_snapshot("2027-01-06", "2027-01-06T12:00:00+08:00", bid="0.85")
        c4 = P.checks(self.server.port, self.server.token, eid).json()
        self.assertEqual(c4["summary"]["inconsistent"], 1)
        self.assertEqual(c4["items"][0]["observation"]["observed"], 850_000)
        self.assertIn("不一致", c4["items"][0]["observation"]["note"])

        # 低质量证据：未知采集时点（无 observed_at）不进入自动证据；缺目标行；同键重复（ambiguous）；早于参考时点
        s_unknown = self._add_evidence_snapshot("2027-01-07", None, bid="0.10")
        s_missing = self._add_evidence_snapshot("2027-01-08", "2027-01-08T12:00:00+08:00", bid="0.90",
                                                 keyword_id="00801", term="other term")
        # 同实体键重复两行（C1/G1/关键词/00101）→ ambiguous_target
        dup_sheets = B.simple_ads_sheets("2027-01-09", [
            {"campaign_id": "C1", "campaign_name": F.C1_NAME, "group_id": "G1", "keyword_id": "00101",
             "term": "demo term", "match_type": "精准", "state": "已启用", "bid": "0.90", "metrics": (1000, 20, 10, 40, 2)},
            {"campaign_id": "C1", "campaign_name": F.C1_NAME, "group_id": "G1", "keyword_id": "00101",
             "term": "demo term", "match_type": "广泛", "state": "已启用", "bid": "0.90", "metrics": (1000, 20, 10, 40, 2)},
        ])
        dup_res = self.import_file("ads_dup_ev.xlsx", xlsx_bytes(dup_sheets), kind="ads", key=key("dup-ev"))
        s_ambiguous = P.set_snapshot_observed_at_by_batch(self.config.db_path, dup_res["batch_id"], "2027-01-09T12:00:00+08:00")
        # 早于参考时点的快照（自动扫描忽略）；其证据若显式给出早于参考时点也应标 before_reference_time
        s_early = self._add_evidence_snapshot("2027-01-02", "2027-01-03T09:00:00+08:00", bid="0.90")

        c5 = P.checks(self.server.port, self.server.token, eid).json()
        self.assertEqual(c5["summary"]["inconsistent"], 1)  # 最新可靠观察仍为 S4，不被低质量覆盖
        self.assertEqual(c5["items"][0]["observation"]["observed"], 850_000)
        self.assertEqual(c5["items"][0]["observation"]["observed_at"], "2027-01-06T12:00:00+08:00")
        ev_by_snap = {e.get("snapshot_id"): e for e in c5["items"][0]["evidence"] if e.get("snapshot_id")}
        self.assertFalse(ev_by_snap[s_missing]["valid"])
        self.assertEqual(ev_by_snap[s_missing]["reason"], "missing_target")
        self.assertFalse(ev_by_snap[s_ambiguous]["valid"])
        self.assertEqual(ev_by_snap[s_ambiguous]["reason"], "ambiguous_target")
        self.assertNotIn(s_unknown, ev_by_snap)  # 无 observed_at 不进入自动证据
        self.assertNotIn(s_early, ev_by_snap)    # 早于参考时点不进入自动证据
        for snap_id in (s2, s3, s4):
            self.assertTrue(ev_by_snap[snap_id]["valid"], snap_id)
        # 历史证据可追溯（含有效与无效项）
        self.assertTrue(set([s2, s3, s4, s_missing, s_ambiguous]).issubset(set(ev_by_snap.keys())))
        # 显式证据：未知时点 → 待核验缺采集时点，不覆盖最新可靠观察
        rec_unknown = P.record_evidence(self.server.port, self.server.token, eid,
                                        {"action_id": aid, "snapshot_id": s_unknown, "note": "未知采集时点"})
        self.assertEqual(rec_unknown.status, 200, rec_unknown.text)
        ev_unknown = rec_unknown.json()["event_id"]
        c6 = P.checks(self.server.port, self.server.token, eid).json()
        self.assertEqual(c6["summary"]["inconsistent"], 1)
        entry_u = [e for e in c6["items"][0]["evidence"] if e["evidence_id"] == ev_unknown][0]
        self.assertFalse(entry_u["valid"])
        self.assertEqual(entry_u["reason"], "missing_collection_time")

        # 显式提供早于参考时点的采集时点 → before_reference_time
        rec_early = P.record_evidence(self.server.port, self.server.token, eid,
                                      {"action_id": aid, "snapshot_id": s_unknown, "observed_at": "2027-01-03T09:00:00+08:00"})
        self.assertEqual(rec_early.status, 200, rec_early.text)
        c7 = P.checks(self.server.port, self.server.token, eid).json()
        entry_e = [e for e in c7["items"][0]["evidence"] if e["evidence_id"] == rec_early.json()["event_id"]][0]
        self.assertFalse(entry_e["valid"])
        self.assertEqual(entry_e["reason"], "before_reference_time")

        # 显式提供晚于参考时点的采集时点 → 该显式证据可成为最新可靠观察（0.10 → 不一致）；撤销后回退 S4
        rec_late = P.record_evidence(self.server.port, self.server.token, eid,
                                     {"action_id": aid, "snapshot_id": s_unknown, "observed_at": "2027-01-10T10:00:00+08:00"})
        self.assertEqual(rec_late.status, 200, rec_late.text)
        ev_late = rec_late.json()["event_id"]
        c8 = P.checks(self.server.port, self.server.token, eid).json()
        self.assertEqual(c8["items"][0]["observation"]["observed"], 100_000)
        self.assertEqual(c8["items"][0]["observation"]["observed_at"], "2027-01-10T10:00:00+08:00")
        rev_late = P.revoke_evidence(self.server.port, self.server.token, eid, ev_late)
        self.assertEqual(rev_late.status, 200, rev_late.text)
        c9 = P.checks(self.server.port, self.server.token, eid).json()
        self.assertEqual(c9["items"][0]["observation"]["observed"], 850_000)
        # 撤销未知时点/早于参考时点的显式证据（幂等）
        P.revoke_evidence(self.server.port, self.server.token, eid, ev_unknown)
        P.revoke_evidence(self.server.port, self.server.token, eid, rec_early.json()["event_id"])
        c10 = P.checks(self.server.port, self.server.token, eid).json()
        self.assertEqual(c10["items"][0]["observation"]["observed"], 850_000)

        # 撤销 S4 → 仍为原值（S3）；重复撤销同证据幂等；撤销 S3 → 已匹配（S2）
        rev4 = P.revoke_evidence(self.server.port, self.server.token, eid, f"snap:{s4}")
        self.assertEqual(rev4.status, 200, rev4.text)
        c11 = P.checks(self.server.port, self.server.token, eid).json()
        self.assertEqual(c11["summary"]["unchanged"], 1)
        self.assertEqual(c11["items"][0]["observation"]["observed"], 1_000_000)
        self.assertEqual(c11["items"][0]["observation"]["observed_at"], "2027-01-05T12:00:00+08:00")
        e_s4 = [e for e in c11["items"][0]["evidence"] if e.get("snapshot_id") == s4][0]
        self.assertTrue(e_s4["revoked"])
        self.assertEqual(e_s4["reason"], "evidence_revoked")
        rev4b = P.revoke_evidence(self.server.port, self.server.token, eid, f"snap:{s4}")
        self.assertEqual(rev4b.status, 200)
        self.assertTrue(rev4b.json().get("already_revoked"))
        rev3 = P.revoke_evidence(self.server.port, self.server.token, eid, f"snap:{s3}")
        self.assertEqual(rev3.status, 200)
        c12 = P.checks(self.server.port, self.server.token, eid).json()
        self.assertEqual(c12["summary"]["matched"], 1)
        self.assertEqual(c12["items"][0]["observation"]["observed"], 900_000)
        self.assertEqual(c12["items"][0]["observation"]["observed_at"], "2027-01-04T12:00:00+08:00")

        # 撤销 S2 → 无可靠证据 → 待核验（evidence_revoked，不能判未执行）；导出状态/提交仍独立保持
        rev2 = P.revoke_evidence(self.server.port, self.server.token, eid, f"snap:{s2}")
        self.assertEqual(rev2.status, 200)
        c13 = P.checks(self.server.port, self.server.token, eid).json()
        self.assertEqual(c13["summary"]["unverified"], 1)
        obs13 = c13["items"][0]["observation"]
        self.assertEqual(obs13["status"], "unverified")
        self.assertIn("evidence_revoked", obs13["reasons"])
        self.assertIn("不能判未执行", obs13["note"])
        self.assertEqual(c13["export_status"], "generated")
        self.assertTrue(c13["submit"]["submitted"])

        # 证据请求校验：非法动作、跨范围快照、非法时间
        bad_action = P.record_evidence(self.server.port, self.server.token, eid,
                                       {"action_id": "AC-NOT-EXIST", "snapshot_id": s_unknown, "observed_at": "2027-01-10T10:00:00+08:00"})
        self.assertEqual(bad_action.status, 422)
        self.assertEqual(bad_action.json()["error"]["code"], "ACTION_NOT_IN_EXPORT")
        bad_time = P.record_evidence(self.server.port, self.server.token, eid,
                                     {"action_id": aid, "snapshot_id": s_unknown, "observed_at": "not-a-time"})
        self.assertEqual(bad_time.status, 400)
        self.assertEqual(bad_time.json()["error"]["code"], "INVALID_TIMESTAMP")
        # 跨范围快照（独立产品 OTHER99）
        pv_other = self.preview_ready("ads_other.xlsx", P.simple_keyword_ads("2027-01-11", "0.90"), kind="ads")
        patched = self.api("PATCH", f"/api/v1/previews/{pv_other['preview_id']}",
                           body={"revision": pv_other["revision"], "product_mapping": {"DEMO01": "OTHER99"}})
        self.assertEqual(patched.status, 200, patched.text)
        pv_o = patched.json()
        self.assertTrue(pv_o["can_confirm"], pv_o.get("errors"))
        self.confirm(pv_other["preview_id"], pv_o["revision"], key=key("other-scope"))
        other_scope = self.scope("OTHER99")["scope_id"]
        other_batch = self.db_rows("SELECT b.id FROM batch b JOIN snapshot s ON s.batch_id = b.id WHERE s.scope_id = ? AND b.kind='ads' ORDER BY b.imported_at DESC", (other_scope,))[0]["id"]
        other_snap = P.set_snapshot_observed_at_by_batch(self.config.db_path, other_batch, "2027-01-12T10:00:00+08:00")
        cross = P.record_evidence(self.server.port, self.server.token, eid,
                                  {"action_id": aid, "snapshot_id": other_snap, "observed_at": "2027-01-12T10:00:00+08:00"})
        self.assertEqual(cross.status, 422)
        self.assertEqual(cross.json()["error"]["code"], "EVIDENCE_SCOPE_MISMATCH")

        # 后续同对象同字段的另一次导出：分开提示，不用一次当前值证明多次历史动作
        self.clock.set("2027-01-06T13:00:00+08:00")
        rv2 = P.create_review(self.server.port, self.server.token, ctx["scope_id"]).json()
        rid2 = rv2["review_id"]
        a1_2 = [r for r in rv2["rows"] if str(r["target_id"]) == "00101"][0]
        P.patch_rows(self.server.port, self.server.token, rid2, 1, [{"row_id": a1_2["row_id"], "selected": True}])
        prev2 = P.preview_review(self.server.port, self.server.token, rid2).json()
        _, job2 = P.export_and_wait(self.server.port, self.server.token, rid2, prev2["digest"], key=key("later"))
        self.assertEqual(job2["state"], "ready", job2.get("error"))
        eid2 = job2["result_id"]
        c_first = P.checks(self.server.port, self.server.token, eid).json()
        later = c_first["items"][0].get("later_exports") or []
        self.assertTrue(any(x["export_id"] == eid2 for x in later), later)
        self.assertEqual(c_first["items"][0]["observation"]["status"], "unverified")  # 自身观察状态不被后续导出改写
        c_second = P.checks(self.server.port, self.server.token, eid2).json()
        self.assertEqual(c_second["items"][0].get("later_exports") or [], [])
        self.assertEqual(c_second["reference_time_source"], "export_created_at")

    def test_T13_pause_state_checks_matched_unchanged_inconsistent_and_revoke(self):
        ctx = self._prepare_export(action="pause", target="00102", key_prefix="pause")
        eid = ctx["export_id"]
        c0 = P.checks(self.server.port, self.server.token, eid).json()
        item0 = c0["items"][0]
        self.assertEqual((item0["field"], item0["before"], item0["expected"]), ("state", "已启用", "已暂停"))
        self.assertEqual(c0["summary"]["unverified"], 1)

        s_paused = self._add_evidence_snapshot("2027-01-04", "2027-01-04T12:00:00+08:00", bid="0.80",
                                               keyword_id="00102", campaign_id="C2", group_id="G2",
                                               term="DEMO TERM", match_type="广泛", state="已暂停")
        c1 = P.checks(self.server.port, self.server.token, eid).json()
        self.assertEqual(c1["summary"]["matched"], 1)
        self.assertEqual(c1["items"][0]["observation"]["observed"], "已暂停")

        s_orig = self._add_evidence_snapshot("2027-01-05", "2027-01-05T12:00:00+08:00", bid="0.80",
                                             keyword_id="00102", campaign_id="C2", group_id="G2",
                                             term="DEMO TERM", match_type="广泛", state="已启用")
        c2 = P.checks(self.server.port, self.server.token, eid).json()
        self.assertEqual(c2["summary"]["unchanged"], 1)
        self.assertEqual(c2["items"][0]["observation"]["observed"], "已启用")

        s_other = self._add_evidence_snapshot("2027-01-06", "2027-01-06T12:00:00+08:00", bid="0.80",
                                              keyword_id="00102", campaign_id="C2", group_id="G2",
                                              term="DEMO TERM", match_type="广泛", state="已归档")
        c3 = P.checks(self.server.port, self.server.token, eid).json()
        self.assertEqual(c3["summary"]["inconsistent"], 1)
        self.assertEqual(c3["items"][0]["observation"]["observed"], "已归档")

        # 撤销最近证据 → 回退到上一条（仍为原值）
        rv = P.revoke_evidence(self.server.port, self.server.token, eid, f"snap:{s_other}")
        self.assertEqual(rv.status, 200, rv.text)
        c4 = P.checks(self.server.port, self.server.token, eid).json()
        self.assertEqual(c4["summary"]["unchanged"], 1)
        self.assertEqual(c4["items"][0]["observation"]["observed_at"], "2027-01-05T12:00:00+08:00")


if __name__ == "__main__":
    unittest.main(verbosity=2)

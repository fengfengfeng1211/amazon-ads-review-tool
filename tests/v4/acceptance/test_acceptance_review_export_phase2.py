# -*- coding: utf-8 -*-
"""T8 独立验收：人工复核草稿、标准 SP 上传表导出（合成模板 + 本地脱敏真实模板空壳）、
读回校验、幂等/下载/提交/历史、阻止项与失败无半成品。
"""
from __future__ import annotations

import hashlib
import io
import json
import shutil
import sys
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
TESTS_V4 = HERE.parent
REPO_ROOT = TESTS_V4.parents[1]
for p in (str(HERE), str(TESTS_V4), str(REPO_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from base import AcceptanceServerCase, S, F, B, xlsx_bytes  # noqa: E402
from conftest import multipart_body  # noqa: E402
import phase2_support as P  # noqa: E402


def key(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def ads_with_targeting_sheets():
    """S1 基准 + 一条商品定向行 T0001（点击 10、竞价 0.80），用于多层级暂停/调价导出。"""
    sheets = F.ads_s1_sheets()
    rows = sheets[0]["rows"]
    rows.append(F.ads_row(
        entity="商品定向", campaign_id="C1", campaign_name=F.C1_NAME, group_id="G1", group_name="组G1",
        state="已启用", targeting_expression='asin="B0DEMO00099"', targeting_id="T0001",
        targeting_name="ASIN 定向", bid="0.80", impressions=500, clicks=10, spend=4, sales=0, orders=0,
        report_start="2027-01-03", report_end="2027-01-03",
    ))
    return sheets


def duplicate_keyword_sheets():
    """S1 基准 + 同实体键重复关键词（同 C1/G1/00101，匹配方式不同）。"""
    sheets = F.ads_s1_sheets()
    rows = sheets[0]["rows"]
    rows.append(F.ads_row(
        entity="关键词", campaign_id="C1", campaign_name=F.C1_NAME, group_id="G1", group_name="组G1",
        state="已启用", keyword_text="demo term", keyword_id="00101", match_type="广泛", bid="0.50",
        impressions=1000, clicks=20, spend=10, sales=40, orders=2,
        report_start="2027-01-03", report_end="2027-01-03",
    ))
    return sheets


def row_cols(row_cells, header):
    return row_cells[P.col_index(header)]


class TestReviewAcceptance(AcceptanceServerCase):
    def _setup_r1(self):
        self.import_file("ads_S1.xlsx", F.ads_s1_xlsx(), kind="ads", key=key("s1"))
        scope_id = self.scope("DEMO01")["scope_id"]
        rs = P.r1_published(self.server.port, self.server.token)
        return scope_id, rs

    def test_review_draft_revision_filters_manual_notes_and_frozen_conflicts(self):
        scope_id, rs1 = self._setup_r1()
        resp = P.create_review(self.server.port, self.server.token, scope_id)
        self.assertEqual(resp.status, 200, resp.text)
        rv = resp.json()
        review_id = rv["review_id"]
        self.assertEqual(rv["revision"], 1)
        self.assertEqual(rv["summary"]["total_candidates"], 2)
        self.assertEqual(rv["summary"]["selected"], 0)
        rows = {str(r["target_id"]): r for r in rv["rows"]}
        self.assertEqual(set(rows), {"00101", "00102"})
        self.assertIsInstance(rows["00101"]["target_id"], str)  # 前导零保持
        self.assertFalse(any(r["selected"] for r in rv["rows"]))
        self.assertEqual(rows["00101"]["proposed_action"], "lower_bid")
        self.assertEqual(rows["00101"]["proposed_bid_u"], 900_000)
        self.assertEqual(rows["00101"]["bid_before_u"], 1_000_000)
        self.assertEqual(rows["00102"]["proposed_bid_u"], 720_000)  # 0.80 - 10%
        a1, a2 = rows["00101"], rows["00102"]

        # 缺 revision 400；旧 revision 409 REVISION_CONFLICT（含 current/requested）
        missing = self.api("PATCH", f"/api/v1/reviews/{review_id}/rows", body={"rows": [{"row_id": a1["row_id"], "selected": True}]})
        self.assertEqual(missing.status, 400)
        conflict = P.patch_rows(self.server.port, self.server.token, review_id, 99, [{"row_id": a1["row_id"], "selected": True}])
        self.assertEqual(conflict.status, 409)
        cerr = conflict.json()["error"]
        self.assertEqual(cerr["code"], "REVISION_CONFLICT")
        self.assertEqual((cerr["current_revision"], cerr["requested_revision"]), (1, 99))
        self.assertEqual(P.get_review(self.server.port, self.server.token, review_id).json()["revision"], 1)

        # 勾选 A1 → rev2；筛选不丢选择
        p1 = P.patch_rows(self.server.port, self.server.token, review_id, 1, [{"row_id": a1["row_id"], "selected": True}])
        self.assertEqual(p1.status, 200, p1.text)
        self.assertEqual(p1.json()["revision"], 2)
        self.assertEqual(p1.json()["summary"]["selected"], 1)
        filt = P.get_review(self.server.port, self.server.token, review_id, "&q=00102").json()
        self.assertEqual(filt["total"], 1)
        self.assertEqual(filt["summary"]["selected"], 1)
        self.assertEqual(filt["summary"]["filtered_selected"], 0)
        self.assertEqual(filt["summary"]["selected_hidden_by_filter"], 1)
        only_sel = P.get_review(self.server.port, self.server.token, review_id, "&selected=true").json()
        self.assertEqual([r["target_id"] for r in only_sel["rows"]], ["00101"])

        # 全选当前筛选（q=00102）→ A2 也选中（rev3），筛选外 A1 仍保留；取消当前筛选（rev4）
        sf1 = P.patch_rows(self.server.port, self.server.token, review_id, 2, [], select_filter={"q": "00102"}, select_filter_selected=True)
        self.assertEqual(sf1.status, 200, sf1.text)
        self.assertEqual(sf1.json()["revision"], 3)
        self.assertEqual(sf1.json()["summary"]["selected"], 2)
        sf2 = P.patch_rows(self.server.port, self.server.token, review_id, 3, [], select_filter={"q": "00102"}, select_filter_selected=False)
        self.assertEqual(sf2.status, 200, sf2.text)
        self.assertEqual(sf2.json()["revision"], 4)
        self.assertEqual(sf2.json()["summary"]["selected"], 1)
        rows_now = {r["target_id"]: r for r in sf2.json()["rows"]}
        self.assertTrue(rows_now["00101"]["selected"])
        self.assertFalse(rows_now["00102"]["selected"])

        # 人工动作：A2 改暂停（关键词允许）+ 备注；A1 改最终竞价 0.85 + 备注
        p2 = P.patch_rows(self.server.port, self.server.token, review_id, 4, [
            {"row_id": a2["row_id"], "selected": True, "action": "暂停", "note": "人工暂停 A2"},
        ])
        self.assertEqual(p2.status, 200, p2.text)
        self.assertEqual(p2.json()["revision"], 5)
        a2_row = [r for r in p2.json()["rows"] if r["target_id"] == "00102"][0]
        self.assertEqual(a2_row["effective_action"], "pause")
        self.assertEqual((a2_row["field"], a2_row["before"], a2_row["after"]), ("state", "已启用", "已暂停"))
        self.assertEqual(a2_row["note"], "人工暂停 A2")
        p3 = P.patch_rows(self.server.port, self.server.token, review_id, 5, [
            {"row_id": a1["row_id"], "bid_u": 850_000, "note": "人工改价 0.85"},
        ])
        self.assertEqual(p3.status, 200, p3.text)
        self.assertEqual(p3.json()["revision"], 6)
        a1_row = [r for r in p3.json()["rows"] if r["target_id"] == "00101"][0]
        self.assertEqual(a1_row["final_override"]["bid_u"], 850_000)
        self.assertEqual(a1_row["proposed_bid_u"], 900_000)
        self.assertEqual(a1_row["note"], "人工改价 0.85")

        # 人工动作边界/未知行拒绝（不增加 revision）
        bad_obs = P.patch_rows(self.server.port, self.server.token, review_id, 6, [{"row_id": a1["row_id"], "action": "观察"}])
        self.assertEqual(bad_obs.status, 422)
        self.assertEqual(bad_obs.json()["error"]["code"], "ACTION_NOT_ALLOWED")
        bad_act = P.patch_rows(self.server.port, self.server.token, review_id, 6, [{"row_id": a1["row_id"], "action": "优化Listing"}])
        self.assertEqual(bad_act.status, 422)
        bad_row = P.patch_rows(self.server.port, self.server.token, review_id, 6, [{"row_id": "R-NOT-EXIST", "selected": True}])
        self.assertEqual(bad_row.status, 422)
        self.assertEqual(bad_row.json()["error"]["code"], "ROW_NOT_IN_REVIEW")
        self.assertEqual(P.get_review(self.server.port, self.server.token, review_id).json()["revision"], 6)

        # 新规则版本冻结提示（info）：发布 v2 后旧草稿仍绑定旧版本，提示 RULESET_OUTDATED/frozen
        rv2 = P.create_ruleset(self.server.port, self.server.token, {
            "owner": "common", "name": "T8 v2", "enabled": True,
            "rules": [{"id": "R1", "name": "v2 阈值15", "entities": ["关键词"], "action": "降低竞价",
                       "bid_delta": {"type": "percent", "value": 0.1},
                       "conditions": [{"field": "点击量", "op": ">=", "value": 15}]}],
        }).json()
        P.publish_ruleset(self.server.port, self.server.token, rv2["id"])
        frozen = P.get_review(self.server.port, self.server.token, review_id).json()
        outdated = [c for c in frozen.get("conflicts", []) if c["code"] == "RULESET_OUTDATED"]
        self.assertEqual(len(outdated), 1, frozen.get("conflicts"))
        self.assertTrue(outdated[0]["frozen"])
        self.assertEqual(outdated[0]["bound_ruleset_id"], rs1["id"])
        self.assertEqual(outdated[0]["latest_ruleset_id"], rv2["id"])
        self.assertEqual(outdated[0]["severity"], "info")
        # 旧草稿预览仍按冻结旧规则（R1 10%）正常
        prev_old = P.preview_review(self.server.port, self.server.token, review_id)
        self.assertEqual(prev_old.status, 200, prev_old.text)
        self.assertEqual(prev_old.json()["rules_id"], rs1["id"])
        self.assertEqual(prev_old.json()["rules_ver"], rs1["ver"])
        self.assertEqual(prev_old.json()["total_changes"], 2)

        # 新快照覆盖旧快照：旧草稿出现阻止冲突 SNAPSHOT_SUPERSEDED，预览 409、不可导出
        amend = F.ads_s1_xlsx(amend=True)
        res2 = self.import_file("ads_S1_amend.xlsx", amend, kind="ads", choice="override", key=key("amend"))
        self.assertTrue(res2["batch_id"])
        blocked_review = P.get_review(self.server.port, self.server.token, review_id).json()
        sup = [c for c in blocked_review.get("conflicts", []) if c["code"] == "SNAPSHOT_SUPERSEDED"]
        self.assertEqual(len(sup), 1, blocked_review.get("conflicts"))
        self.assertEqual(sup[0]["severity"], "blocking")
        prev_blocked = P.preview_review(self.server.port, self.server.token, review_id)
        self.assertEqual(prev_blocked.status, 409, prev_blocked.text)
        self.assertEqual(prev_blocked.json()["error"]["code"], "SNAPSHOT_SUPERSEDED")
        # 旧 digest 导出也不得静默沿用旧价格
        exp_blocked = P.create_export(self.server.port, self.server.token, review_id, "stale-digest", key=key("old"))
        self.assertEqual(exp_blocked.status, 409)
        self.assertEqual(self.db_count("export_run"), 0)
        self.assertEqual(self.db_count("action"), 0)

    def test_review_multilevel_actions_blocking_zero_rows_and_duplicate_conflict(self):
        # 多层级候选：活动/组/定向/关键词暂停；不含商品广告；人工调价越界拒绝
        self.import_file("ads_entities.xlsx", xlsx_bytes(ads_with_targeting_sheets()), kind="ads", key=key("ent"))
        scope_id = self.scope("DEMO01")["scope_id"]
        rs = P.create_ruleset(self.server.port, self.server.token, {
            "owner": "common", "name": "层级暂停", "enabled": True,
            "rules": [
                {"id": "P_KW", "entities": ["关键词"], "action": "暂停", "conditions": [{"field": "点击量", "op": ">=", "value": 10}]},
                {"id": "P_CP", "entities": ["广告活动"], "action": "暂停", "conditions": [{"field": "点击量", "op": ">=", "value": 15}]},
                {"id": "P_GP", "entities": ["广告组"], "action": "暂停", "conditions": [{"field": "点击量", "op": ">=", "value": 15}]},
                {"id": "P_TG", "entities": ["商品定向"], "action": "暂停", "conditions": [{"field": "点击量", "op": ">=", "value": 10}]},
            ],
        }).json()
        P.publish_ruleset(self.server.port, self.server.token, rs["id"])
        rv = P.create_review(self.server.port, self.server.token, scope_id).json()
        review_id = rv["review_id"]
        entities = sorted(r["entity"] for r in rv["rows"])
        self.assertNotIn("商品广告", entities)
        self.assertEqual(entities, sorted(["关键词", "关键词", "广告活动", "广告组", "商品定向"]))
        rows = rv["rows"]
        by_entity = {}
        for r in rows:
            by_entity.setdefault(r["entity"], []).append(r)
        kw_rows = by_entity["关键词"]
        a1 = [r for r in kw_rows if r["target_id"] == "00101"][0]
        a2 = [r for r in kw_rows if r["target_id"] == "00102"][0]
        campaign_row = by_entity["广告活动"][0]
        group_row = by_entity["广告组"][0]
        targeting_row = by_entity["商品定向"][0]

        # 0 行：预览 can_export=false，EXPORT_NO_ROWS；导出 422，无记录无文件
        prev0 = P.preview_review(self.server.port, self.server.token, review_id)
        self.assertEqual(prev0.status, 200, prev0.text)
        p0 = prev0.json()
        self.assertFalse(p0["can_export"])
        self.assertEqual(p0["total_changes"], 0)
        self.assertIn("EXPORT_NO_ROWS", [x["code"] for x in p0["blocking_reasons"]])
        exp0 = P.create_export(self.server.port, self.server.token, review_id, p0["digest"], key=key("zero"))
        self.assertEqual(exp0.status, 422)
        self.assertEqual(exp0.json()["error"]["code"], "EXPORT_NO_ROWS")
        self.assertEqual(self.db_count("export_run"), 0)
        self.assertEqual(self.db_count("action"), 0)
        self.assertEqual(list(Path(self.config.exports_dir).glob("*.xlsx")), [])

        # 人工动作/实体越界拒绝：活动/组不能调价；关键词不能改观察/优化Listing
        bad_cp = P.patch_rows(self.server.port, self.server.token, review_id, 1, [
            {"row_id": campaign_row["row_id"], "selected": True, "action": "提高竞价", "bid_u": 1_100_000},
        ])
        self.assertEqual(bad_cp.status, 422)
        self.assertEqual(bad_cp.json()["error"]["code"], "ACTION_ENTITY_NOT_ALLOWED")
        bad_gp = P.patch_rows(self.server.port, self.server.token, review_id, 1, [
            {"row_id": group_row["row_id"], "selected": True, "action": "降低竞价", "bid_u": 500_000},
        ])
        self.assertEqual(bad_gp.status, 422)
        self.assertEqual(bad_gp.json()["error"]["code"], "ACTION_ENTITY_NOT_ALLOWED")

        # 全选：A1 人工降低竞价 1.20（高于原值 1.00）→ 预览阻止 INVALID_DIRECTION；导出 422 EXPORT_BLOCKED
        sel_rows = [
            {"row_id": campaign_row["row_id"], "selected": True},
            {"row_id": group_row["row_id"], "selected": True},
            {"row_id": a2["row_id"], "selected": True},
            {"row_id": targeting_row["row_id"], "selected": True},
            {"row_id": a1["row_id"], "selected": True, "action": "降低竞价", "bid_u": 1_200_000},
        ]
        p_sel = P.patch_rows(self.server.port, self.server.token, review_id, 1, sel_rows)
        self.assertEqual(p_sel.status, 200, p_sel.text)
        rev = p_sel.json()["revision"]
        prev_bad = P.preview_review(self.server.port, self.server.token, review_id)
        self.assertEqual(prev_bad.status, 200, prev_bad.text)
        pb = prev_bad.json()
        self.assertEqual(pb["blocked"], 1)
        self.assertEqual(pb["blocked_rows"][0]["code"], "INVALID_DIRECTION")
        self.assertFalse(pb["can_export"])
        exp_bad = P.create_export(self.server.port, self.server.token, review_id, pb["digest"], key=key("blocked"))
        self.assertEqual(exp_bad.status, 422)
        self.assertEqual(exp_bad.json()["error"]["code"], "EXPORT_BLOCKED")
        self.assertEqual(self.db_count("export_run"), 0)
        self.assertEqual(list(Path(self.config.exports_dir).glob("*.xlsx")), [])

        # 修正 A1 为 0.95（低于原值）：预览 5 条修改（活动/组/关键词A1/关键词A2/商品定向）
        fix = P.patch_rows(self.server.port, self.server.token, review_id, rev, [
            {"row_id": a1["row_id"], "bid_u": 950_000},
        ])
        self.assertEqual(fix.status, 200, fix.text)
        prev_ok = P.preview_review(self.server.port, self.server.token, review_id).json()
        self.assertTrue(prev_ok["can_export"], prev_ok)
        self.assertEqual(prev_ok["total_changes"], 5)
        self.assertEqual(prev_ok["blocked"], 0)
        order = [(r["entity"], r["target_id"]) for r in prev_ok["rows"]]
        # 按源行顺序：活动(C1)、组(G1)、关键词A1(00101)、关键词A2(00102)、商品定向(T0001)
        self.assertEqual(order, [("广告活动", "C1"), ("广告组", "G1"), ("关键词", "00101"), ("关键词", "00102"), ("商品定向", "T0001")])
        actions = {r["target_id"]: r["action"] for r in prev_ok["rows"]}
        self.assertEqual(actions["C1"], "pause")
        self.assertEqual(actions["G1"], "pause")
        self.assertEqual(actions["T0001"], "pause")
        self.assertEqual(actions["00102"], "pause")
        self.assertEqual(actions["00101"], "lower_bid")
        self.assertEqual(prev_ok["rows"][2]["after_u"], 950_000)

    def test_duplicate_entity_conflict_blocks_export(self):
        self.import_file("ads_S1_dup.xlsx", xlsx_bytes(duplicate_keyword_sheets()), kind="ads", key=key("dup"))
        scope_id = self.scope("DEMO01")["scope_id"]
        P.r1_published(self.server.port, self.server.token)
        rv = P.create_review(self.server.port, self.server.token, scope_id).json()
        review_id = rv["review_id"]
        dups = [r for r in rv["rows"] if r["target_id"] == "00101"]
        self.assertEqual(len(dups), 2)
        p = P.patch_rows(self.server.port, self.server.token, review_id, 1,
                         [{"row_id": r["row_id"], "selected": True, "action": "暂停"} for r in rv["rows"]])
        self.assertEqual(p.status, 200, p.text)
        prev = P.preview_review(self.server.port, self.server.token, review_id)
        self.assertEqual(prev.status, 200, prev.text)
        pj = prev.json()
        self.assertFalse(pj["can_export"])
        self.assertEqual(pj["blocked"], 2)
        self.assertEqual({b["code"] for b in pj["blocked_rows"]}, {"DUPLICATE_ENTITY_CONFLICT"})
        exp = P.create_export(self.server.port, self.server.token, review_id, pj["digest"], key=key("dup-exp"))
        self.assertEqual(exp.status, 422)
        self.assertEqual(exp.json()["error"]["code"], "EXPORT_BLOCKED")
        self.assertEqual(self.db_count("export_run"), 0)
        self.assertEqual(self.db_count("action"), 0)
        self.assertEqual(list(Path(self.config.exports_dir).glob("*.xlsx")), [])


class TestStandardExportAcceptance(AcceptanceServerCase):
    def _ready_review_two_rows(self):
        self.import_file("ads_S1.xlsx", F.ads_s1_xlsx(), kind="ads", key=key("s1"))
        scope_id = self.scope("DEMO01")["scope_id"]
        rs = P.r1_published(self.server.port, self.server.token)
        rv = P.create_review(self.server.port, self.server.token, scope_id).json()
        review_id = rv["review_id"]
        rows = {str(r["target_id"]): r for r in rv["rows"]}
        a1, a2 = rows["00101"], rows["00102"]
        # 故意先选 A2 再选 A1，验证导出按源顺序而非选择顺序
        p1 = P.patch_rows(self.server.port, self.server.token, review_id, 1, [
            {"row_id": a2["row_id"], "selected": True, "note": "A2 人工确认"},
        ])
        self.assertEqual(p1.status, 200, p1.text)
        p2 = P.patch_rows(self.server.port, self.server.token, review_id, 2, [
            {"row_id": a1["row_id"], "selected": True, "note": "A1 人工确认"},
        ])
        self.assertEqual(p2.status, 200, p2.text)
        return scope_id, rs, review_id, a1, a2

    def test_synthetic_template_export_readback_idempotency_download_submit_history_restart(self):
        scope_id, rs, review_id, a1, a2 = self._ready_review_two_rows()
        prev = P.preview_review(self.server.port, self.server.token, review_id)
        self.assertEqual(prev.status, 200, prev.text)
        pj = prev.json()
        self.assertTrue(pj["can_export"])
        self.assertEqual(pj["digest"] != "", True)
        digest = pj["digest"]
        self.assertEqual(pj["total_changes"], 2)
        self.assertEqual([r["target_id"] for r in pj["rows"]], ["00101", "00102"])  # 源顺序
        self.assertEqual([r["after_u"] for r in pj["rows"]], [900_000, 720_000])
        self.assertEqual(pj["excluded_summary"].get("unselected", 0), 0)
        self.assertEqual(pj["source"]["file_name"], "ads_S1.xlsx")
        self.assertEqual(pj["rules_id"], rs["id"])
        self.assertEqual(pj["rules_ver"], rs["ver"])
        # 源文件哈希与模板（无模板文件时应使用合成模板）
        batch = self.db_one("SELECT blob_key, file_hash FROM batch WHERE kind='ads'")
        blob_path = Path(self.config.sources_dir) / batch["blob_key"]
        source_before = blob_path.read_bytes()
        self.assertFalse((Path(self.config.data_dir) / "templates" / "sp_upload_template.xlsx").exists())

        # 幂等：同 key 双击两次 → 同一 job_id；只产出一份导出/两条动作
        exp_key = key("idem")
        e1 = P.create_export(self.server.port, self.server.token, review_id, digest, exp_key)
        e2 = P.create_export(self.server.port, self.server.token, review_id, digest, exp_key)
        self.assertEqual((e1.status, e2.status), (202, 202))
        self.assertEqual(e1.json()["job_id"], e2.json()["job_id"])
        self.assertTrue(e2.json().get("idempotent"))
        job = S.wait_job(self.server.port, self.server.token, e1.json()["job_id"], timeout=30.0)
        self.assertEqual(job["state"], "ready", job.get("error"))
        export_id = job["result_id"]
        self.assertTrue(export_id.startswith("EX"))
        self.assertEqual(self.db_count("export_run"), 1)
        self.assertEqual(self.db_count("action"), 2)
        export_files = list(Path(self.config.exports_dir).glob("*.xlsx"))
        self.assertEqual(len(export_files), 1)

        detail_resp = P.export_detail(self.server.port, self.server.token, export_id)
        self.assertEqual(detail_resp.status, 200, detail_resp.text)
        dj = detail_resp.json()
        self.assertEqual(dj["export_status"], "generated")
        self.assertFalse(dj["submit"]["submitted"])
        self.assertEqual(dj["row_count"], 2)
        self.assertEqual(len(dj["actions"]), 2)
        # O-03：actions 按 ad_row.src_row 排序并带 src_row，与上传表行顺序一致
        self.assertEqual([str(a["before"]["target_id"]) for a in dj["actions"]], ["00101", "00102"])
        self.assertTrue(all(isinstance(a.get("src_row"), int) for a in dj["actions"]), dj["actions"])
        self.assertLess(dj["actions"][0]["src_row"], dj["actions"][1]["src_row"])
        acts_by_target = {str(a["before"]["target_id"]): a for a in dj["actions"]}
        self.assertEqual(acts_by_target["00101"]["desired"]["action"], "lower_bid")
        self.assertEqual(acts_by_target["00101"]["desired"]["bid_u"], 900_000)
        self.assertEqual(acts_by_target["00102"]["desired"]["bid_u"], 720_000)
        self.assertEqual(dj["manifest"]["readback"]["ok"], True)
        self.assertEqual(dj["manifest"]["template"]["source"], "synthetic")
        self.assertEqual(dj["manifest"]["source"]["file_name"], "ads_S1.xlsx")
        self.assertTrue(dj["file"]["exists"])
        self.assertTrue(dj["file"]["sha256_match"])

        # 下载 + 独立读回校验
        dl = P.download_export(self.server.port, self.server.token, export_id)
        self.assertEqual(dl.status, 200)
        self.assertIn("spreadsheet", dl.headers.get("content-type", ""))
        self.assertIn("attachment", dl.headers.get("content-disposition", ""))
        self.assertEqual(dl.headers.get("x-aoas-file-sha256"), dj["manifest"]["file_sha256"])
        self.assertEqual(hashlib.sha256(dl.body).hexdigest(), dj["manifest"]["file_sha256"])
        wb = P.read_workbook_cells(dl.body)
        self.assertEqual(wb["sheetnames"], ["商品推广活动", "SP_COLUMN_IDS", "Config", "Sheet5"])
        self.assertNotIn("标记与上传", wb["sheetnames"])
        self.assertNotIn("动作清单", wb["sheetnames"])
        main = wb["sheets"]["商品推广活动"]
        self.assertEqual(main["state"], "visible")
        self.assertEqual(wb["sheets"]["SP_COLUMN_IDS"]["state"], "veryHidden")
        self.assertEqual(wb["sheets"]["Config"]["state"], "veryHidden")
        self.assertEqual(wb["sheets"]["Sheet5"]["state"], "hidden")
        self.assertEqual(main["max_col"], 59)
        self.assertEqual(main["rows"][0], P.STANDARD_HEADERS)
        self.assertEqual(main["max_row"], 3)  # header + 2 modified rows only
        r2, r3 = main["rows"][1], main["rows"][2]
        self.assertEqual(row_cols(r2, "产品"), "DEMO01")
        self.assertEqual(row_cols(r2, "实体层级"), "关键词")
        self.assertEqual(row_cols(r2, "操作"), "更新")
        self.assertEqual(row_cols(r2, "广告活动编号"), "C1")
        self.assertEqual(row_cols(r2, "广告组编号"), "G1")
        self.assertEqual(row_cols(r2, "关键词编号"), "00101")
        self.assertEqual(row_cols(r2, "关键词文本"), "demo term")
        self.assertEqual(row_cols(r2, "匹配类型"), "精准")
        self.assertEqual(row_cols(r2, "竞价"), 0.9)
        self.assertIsInstance(row_cols(r2, "竞价"), (int, float))
        self.assertIsNone(row_cols(r2, "状态"))  # 调价不改状态
        self.assertIsNone(row_cols(r2, "广告组默认竞价"))
        for h in P.METRIC_HEADERS:
            self.assertIsNone(row_cols(r2, h), h)
            self.assertIsNone(row_cols(r3, h), h)
        self.assertEqual((row_cols(r2, "广告活动编号"), row_cols(r3, "广告活动编号")), ("C1", "C2"))
        self.assertEqual((row_cols(r2, "广告组编号"), row_cols(r3, "广告组编号")), ("G1", "G2"))
        self.assertEqual((row_cols(r2, "关键词编号"), row_cols(r3, "关键词编号")), ("00101", "00102"))
        self.assertEqual(row_cols(r3, "关键词文本"), "DEMO TERM")
        self.assertEqual(row_cols(r3, "匹配类型"), "广泛")
        self.assertEqual(row_cols(r3, "竞价"), 0.72)
        # 隐藏表标准结构
        ids = wb["sheets"]["SP_COLUMN_IDS"]
        self.assertEqual(ids["max_row"], 2)
        self.assertEqual(ids["max_col"], 59)
        self.assertEqual(ids["rows"][0], P.STANDARD_HEADERS)
        cfg = wb["sheets"]["Config"]
        self.assertEqual(cfg["max_row"], 33)
        ver = wb["sheets"]["Sheet5"]
        flat = [v for row in ver["rows"] for v in row if v is not None]
        self.assertIn("Version", flat)
        self.assertIn("Version (1.0)", flat)
        # 原表哈希不变
        self.assertEqual(blob_path.read_bytes(), source_before)

        # 重新下载：字节一致、不新增导出/动作/文件/历史
        dl2 = P.download_export(self.server.port, self.server.token, export_id)
        self.assertEqual(dl2.status, 200)
        self.assertEqual(dl2.body, dl.body)
        self.assertEqual(self.db_count("export_run"), 1)
        self.assertEqual(self.db_count("action"), 2)
        self.assertEqual(len(list(Path(self.config.exports_dir).glob("*.xlsx"))), 1)
        hist = P.list_exports(self.server.port, self.server.token, f"review_id={review_id}").json()
        self.assertEqual(hist["total"], 1)
        item = hist["items"][0]
        self.assertEqual(item["export_id"], export_id)
        self.assertEqual(item["row_count"], 2)
        self.assertTrue(item["readback_ok"])
        self.assertFalse(item["submitted"])

        # 标记已提交（幂等；保留首次 submitted_at 与备注；导出状态不变）
        sub = P.submit_export(self.server.port, self.server.token, export_id,
                              {"note": "T8 人工确认已上传", "submitted_at": "2027-01-03T12:00:00+08:00"})
        self.assertEqual(sub.status, 200, sub.text)
        sj = sub.json()
        self.assertTrue(sj["submit"]["submitted"])
        self.assertEqual(sj["submit"]["submitted_at"], "2027-01-03T12:00:00+08:00")
        self.assertEqual(sj["submit"]["note"], "T8 人工确认已上传")
        self.assertEqual(sj["export_status"], "generated")
        sub2 = P.submit_export(self.server.port, self.server.token, export_id, {})
        self.assertEqual(sub2.status, 200)
        self.assertEqual(sub2.json()["submit"]["submitted_at"], "2027-01-03T12:00:00+08:00")
        self.assertEqual(self.db_count("event", "kind='export_submitted'"), 1)
        chk = P.checks(self.server.port, self.server.token, export_id).json()
        self.assertEqual(chk["reference_time"], "2027-01-03T12:00:00+08:00")
        self.assertEqual(chk["reference_time_source"], "submitted_at")
        self.assertEqual(chk["export_status"], "generated")
        self.assertTrue(chk["submit"]["submitted"])

        # 关闭重开（同隔离数据目录重启应用）后草稿/导出历史/提交恢复
        self.server.stop()
        time.sleep(0.05)
        from aoas_ads.api.app import LocalApplication
        from conftest import start_server
        self.app = LocalApplication(self.config, clock=self.clock, initialize=False)
        self.server = start_server(self.app)
        rvg = P.get_review(self.server.port, self.server.token, review_id).json()
        self.assertEqual(rvg["revision"], 3)
        self.assertEqual(rvg["summary"]["selected"], 2)
        self.assertTrue(all(r["selected"] for r in rvg["rows"]))
        self.assertEqual({r["note"] for r in rvg["rows"]}, {"A1 人工确认", "A2 人工确认"})
        d2 = P.export_detail(self.server.port, self.server.token, export_id).json()
        self.assertEqual(d2["submit"]["submitted_at"], "2027-01-03T12:00:00+08:00")
        self.assertEqual(P.download_export(self.server.port, self.server.token, export_id).body, dl.body)
        self.assertEqual(P.list_exports(self.server.port, self.server.token).json()["total"], 1)

    def test_provided_synthetic_template_and_invalid_template_and_failure_cleanup(self):
        # 1) 自定义合成模板（含自定义隐藏表标记）放入受管 templates/ 后沿用并保留隐藏表
        self.import_file("ads_S1.xlsx", F.ads_s1_xlsx(), kind="ads", key=key("s1"))
        scope_id = self.scope("DEMO01")["scope_id"]
        P.r1_published(self.server.port, self.server.token)
        rv = P.create_review(self.server.port, self.server.token, scope_id).json()
        review_id = rv["review_id"]
        a1 = [r for r in rv["rows"] if r["target_id"] == "00101"][0]
        P.patch_rows(self.server.port, self.server.token, review_id, 1, [{"row_id": a1["row_id"], "selected": True}])
        p1 = P.preview_review(self.server.port, self.server.token, review_id).json()
        tpl_dir = Path(self.config.data_dir) / "templates"
        tpl_dir.mkdir(parents=True, exist_ok=True)
        tpl_path = tpl_dir / "sp_upload_template.xlsx"
        custom_bytes = P.synthetic_template_bytes(marker="T8-CUSTOM-MARKER")
        tpl_path.write_bytes(custom_bytes)
        self.addCleanup(lambda: tpl_path.unlink(missing_ok=True))
        _, job1 = P.export_and_wait(self.server.port, self.server.token, review_id, p1["digest"], key=key("tpl-custom"))
        self.assertEqual(job1["state"], "ready", job1.get("error"))
        ex1 = job1["result_id"]
        det1 = P.export_detail(self.server.port, self.server.token, ex1).json()
        self.assertEqual(det1["manifest"]["template"]["source"], "provided")
        self.assertEqual(det1["manifest"]["template"]["template_sha256"], hashlib.sha256(custom_bytes).hexdigest())
        dl1 = P.download_export(self.server.port, self.server.token, ex1)
        wb1 = P.read_workbook_cells(dl1.body)
        self.assertEqual(wb1["sheets"]["Config"]["rows"][0][0], "T8 合成配置标记")
        self.assertEqual(wb1["sheets"]["Config"]["rows"][0][1], "T8-CUSTOM-MARKER")
        self.assertEqual(wb1["sheets"]["Sheet5"]["rows"][1], ["Marker", "T8-CUSTOM-MARKER"])
        self.assertEqual(wb1["sheets"]["SP_COLUMN_IDS"]["rows"][1], [f"field_{i:02d}" for i in range(1, 60)])
        self.assertEqual(wb1["sheets"]["SP_COLUMN_IDS"]["state"], "veryHidden")
        self.assertEqual(wb1["sheets"]["Config"]["state"], "veryHidden")
        self.assertEqual(wb1["sheets"]["Sheet5"]["state"], "hidden")
        # 模板文件未被导出修改
        self.assertEqual(tpl_path.read_bytes(), custom_bytes)

        # 2) 模板不合格（缺隐藏表）→ 导出 job 失败中文错误、无导出记录/半成品；移除坏模板可重试成功
        from openpyxl import Workbook
        bad_wb = Workbook()
        bad_wb.active.title = "商品推广活动"
        bad_wb.active.append(list(P.STANDARD_HEADERS))
        bad_buf = io.BytesIO()
        bad_wb.save(bad_buf)
        bad_bytes = bad_buf.getvalue()
        tpl_path.write_bytes(bad_bytes)
        # 需要新 review/preview（旧 preview digest 仍可用；直接用新 review 更清晰）
        rv_bad = P.create_review(self.server.port, self.server.token, scope_id).json()
        rid_bad = rv_bad["review_id"]
        a1b = [r for r in rv_bad["rows"] if r["target_id"] == "00101"][0]
        P.patch_rows(self.server.port, self.server.token, rid_bad, 1, [{"row_id": a1b["row_id"], "selected": True}])
        pbad = P.preview_review(self.server.port, self.server.token, rid_bad).json()
        resp_bad = P.create_export(self.server.port, self.server.token, rid_bad, pbad["digest"], key=key("bad-tpl"))
        self.assertEqual(resp_bad.status, 202, resp_bad.text)
        job_bad = S.wait_job(self.server.port, self.server.token, resp_bad.json()["job_id"], timeout=30.0)
        self.assertEqual(job_bad["state"], "failed", job_bad)
        self.assertEqual(job_bad["error"]["code"], "TEMPLATE_SHEET_MISSING")
        self.assertTrue(job_bad["error"]["message"])
        self.assertEqual(self.db_count("export_run"), 1)  # 仍只有前面成功导出
        self.assertEqual(len(list(Path(self.config.exports_dir).glob("*.xlsx"))), 1)
        self.assertEqual([p.name for p in Path(self.config.tmp_dir).glob("export-*")], [])
        # 移除坏模板 → 同 review 重试导出成功
        tpl_path.unlink()
        _, job_ok = P.export_and_wait(self.server.port, self.server.token, rid_bad, pbad["digest"], key=key("after-bad"))
        self.assertEqual(job_ok["state"], "ready", job_ok.get("error"))
        self.assertEqual(self.db_count("export_run"), 2)

        # 3) 导出事务中途失败：无半成品文件/记录，旧记录保留，服务可继续使用
        rv3 = P.create_review(self.server.port, self.server.token, scope_id).json()
        rid3 = rv3["review_id"]
        a13 = [r for r in rv3["rows"] if r["target_id"] == "00101"][0]
        P.patch_rows(self.server.port, self.server.token, rid3, 1, [{"row_id": a13["row_id"], "selected": True}])
        p3 = P.preview_review(self.server.port, self.server.token, rid3).json()
        before_exports = self.db_count("export_run")
        before_actions = self.db_count("action")
        before_files = sorted(p.name for p in Path(self.config.exports_dir).glob("*"))
        with mock.patch("aoas_ads.export.service._write_event", side_effect=RuntimeError("模拟导出写入失败")):
            resp_fail = P.create_export(self.server.port, self.server.token, rid3, p3["digest"], key=key("fail-exp"))
            self.assertEqual(resp_fail.status, 202, resp_fail.text)
            job_fail = S.wait_job(self.server.port, self.server.token, resp_fail.json()["job_id"], timeout=30.0)
        self.assertEqual(job_fail["state"], "failed", job_fail)
        self.assertIn("模拟导出写入失败", job_fail["error"]["message"])
        self.assertEqual(self.db_count("export_run"), before_exports)
        self.assertEqual(self.db_count("action"), before_actions)
        self.assertEqual(sorted(p.name for p in Path(self.config.exports_dir).glob("*")), before_files)
        self.assertEqual([p.name for p in Path(self.config.tmp_dir).glob("export-*")], [])
        # 失败后重试成功
        _, job_retry = P.export_and_wait(self.server.port, self.server.token, rid3, p3["digest"], key=key("retry-exp"))
        self.assertEqual(job_retry["state"], "ready", job_retry.get("error"))
        self.assertEqual(self.db_count("export_run"), before_exports + 1)

    def test_source_hash_mismatch_blocks_export_and_no_half_file(self):
        self.import_file("ads_S1.xlsx", F.ads_s1_xlsx(), kind="ads", key=key("s1-tamper"))
        batch = self.db_one("SELECT id, blob_key FROM batch WHERE kind='ads'")
        blob_path = Path(self.config.sources_dir) / batch["blob_key"]
        original = blob_path.read_bytes()
        self.addCleanup(lambda: blob_path.write_bytes(original))
        scope_id = self.scope("DEMO01")["scope_id"]
        P.r1_published(self.server.port, self.server.token)
        rv = P.create_review(self.server.port, self.server.token, scope_id).json()
        rid = rv["review_id"]
        a1 = [r for r in rv["rows"] if r["target_id"] == "00101"][0]
        P.patch_rows(self.server.port, self.server.token, rid, 1, [{"row_id": a1["row_id"], "selected": True}])
        p = P.preview_review(self.server.port, self.server.token, rid).json()
        # 预览正常，随后篡改源文件副本（模拟源文件不符）
        self.assertTrue(p["can_export"])
        blob_path.write_bytes(original + b"\x00")
        bad = P.create_export(self.server.port, self.server.token, rid, p["digest"], key=key("tamper"))
        self.assertEqual(bad.status, 409, bad.text)
        self.assertEqual(bad.json()["error"]["code"], "SOURCE_HASH_MISMATCH")
        self.assertEqual(self.db_count("export_run"), 0)
        self.assertEqual(self.db_count("action"), 0)
        self.assertEqual(list(Path(self.config.exports_dir).glob("*.xlsx")), [])
        blob_path.write_bytes(original)

    def test_real_sanitized_reference_template_export_structure_levels(self):
        # 参考模板只复制到隔离临时 AOAS_DATA_DIR/templates/，不进入仓库/测试夹具
        if not P.REFERENCE_TEMPLATE.is_file():
            self.skipTest("未提供本地脱敏参考模板 .aoas-dev/reference/sp_upload_template_sanitized.xlsx，跳过真实模板结构验收")
        ref_bytes = P.REFERENCE_TEMPLATE.read_bytes()
        ref_sha = hashlib.sha256(ref_bytes).hexdigest()
        ref_wb = P.read_workbook_cells(ref_bytes)
        self.assertEqual(ref_wb["sheetnames"], ["商品推广活动", "SP_COLUMN_IDS", "Config", "Sheet5"])
        self.assertEqual(ref_wb["sheets"]["商品推广活动"]["rows"][0], P.STANDARD_HEADERS)
        self.assertEqual(ref_wb["sheets"]["商品推广活动"]["state"], "visible")
        self.assertEqual(ref_wb["sheets"]["SP_COLUMN_IDS"]["state"], "veryHidden")
        self.assertEqual(ref_wb["sheets"]["Config"]["state"], "veryHidden")
        self.assertEqual(ref_wb["sheets"]["Sheet5"]["state"], "hidden")

        tpl_dir = Path(self.config.data_dir) / "templates"
        tpl_dir.mkdir(parents=True, exist_ok=True)
        tpl_path = tpl_dir / "sp_upload_template.xlsx"
        tpl_path.write_bytes(ref_bytes)
        self.addCleanup(lambda: tpl_path.unlink(missing_ok=True))
        self.assertEqual(hashlib.sha256(tpl_path.read_bytes()).hexdigest(), ref_sha)

        # 合成广告：S1 + 商品定向 T0001（点击 10）；规则：关键词/定向暂停 + 活动/组暂停
        self.import_file("ads_entities.xlsx", xlsx_bytes(ads_with_targeting_sheets()), kind="ads", key=key("real-tpl"))
        scope_id = self.scope("DEMO01")["scope_id"]
        rs = P.create_ruleset(self.server.port, self.server.token, {
            "owner": "common", "name": "真实模板多层级", "enabled": True,
            "rules": [
                {"id": "P_KW", "entities": ["关键词"], "action": "暂停", "conditions": [{"field": "点击量", "op": ">=", "value": 10}]},
                {"id": "P_CP", "entities": ["广告活动"], "action": "暂停", "conditions": [{"field": "点击量", "op": ">=", "value": 15}]},
                {"id": "P_GP", "entities": ["广告组"], "action": "暂停", "conditions": [{"field": "点击量", "op": ">=", "value": 15}]},
                {"id": "P_TG", "entities": ["商品定向"], "action": "暂停", "conditions": [{"field": "点击量", "op": ">=", "value": 10}]},
            ],
        }).json()
        P.publish_ruleset(self.server.port, self.server.token, rs["id"])
        rv = P.create_review(self.server.port, self.server.token, scope_id).json()
        rid = rv["review_id"]
        by_ent = {}
        for r in rv["rows"]:
            by_ent.setdefault(r["entity"], []).append(r)
        kw_a1 = [r for r in by_ent["关键词"] if r["target_id"] == "00101"][0]
        kw_a2 = [r for r in by_ent["关键词"] if r["target_id"] == "00102"][0]
        cp = by_ent["广告活动"][0]
        gp = by_ent["广告组"][0]
        tg = by_ent["商品定向"][0]
        # 选择：活动/组暂停、关键词 A1 人工降低竞价 0.95、关键词 A2 暂停、商品定向暂停
        patch = P.patch_rows(self.server.port, self.server.token, rid, 1, [
            {"row_id": cp["row_id"], "selected": True},
            {"row_id": gp["row_id"], "selected": True},
            {"row_id": kw_a1["row_id"], "selected": True, "action": "降低竞价", "bid_u": 950_000},
            {"row_id": kw_a2["row_id"], "selected": True},
            {"row_id": tg["row_id"], "selected": True},
        ])
        self.assertEqual(patch.status, 200, patch.text)
        prev = P.preview_review(self.server.port, self.server.token, rid)
        self.assertEqual(prev.status, 200, prev.text)
        pj = prev.json()
        self.assertTrue(pj["can_export"], pj)
        self.assertEqual(pj["total_changes"], 5)
        # 按源行顺序：活动、组、关键词A1、关键词A2、定向
        self.assertEqual([(r["entity"], r["target_id"], r["action"]) for r in pj["rows"]], [
            ("广告活动", "C1", "pause"),
            ("广告组", "G1", "pause"),
            ("关键词", "00101", "lower_bid"),
            ("关键词", "00102", "pause"),
            ("商品定向", "T0001", "pause"),
        ])
        batch = self.db_one("SELECT blob_key FROM batch WHERE kind='ads' AND logical_name='ads_entities.xlsx'")
        source_path = Path(self.config.sources_dir) / batch["blob_key"]
        source_bytes_before = source_path.read_bytes()
        _, job = P.export_and_wait(self.server.port, self.server.token, rid, pj["digest"], key=key("real"))
        self.assertEqual(job["state"], "ready", job.get("error"))
        ex_id = job["result_id"]
        det = P.export_detail(self.server.port, self.server.token, ex_id).json()
        self.assertEqual(det["manifest"]["template"]["source"], "provided")
        self.assertEqual(det["manifest"]["template"]["template_sha256"], ref_sha)
        self.assertTrue(det["manifest"]["readback"]["ok"])
        self.assertEqual(det["row_count"], 5)
        self.assertEqual(len(det["actions"]), 5)
        # O-03：actions 按源行顺序并带 src_row，与上传表主表 5 行顺序一致
        self.assertEqual([a["before"]["entity"] for a in det["actions"]], ["广告活动", "广告组", "关键词", "关键词", "商品定向"])
        self.assertEqual([str(a["before"]["target_id"]) for a in det["actions"]], ["C1", "G1", "00101", "00102", "T0001"])
        self.assertTrue(all(isinstance(a.get("src_row"), int) for a in det["actions"]))
        self.assertEqual([a["src_row"] for a in det["actions"]], sorted(a["src_row"] for a in det["actions"]))
        # 下载并逐项与参考模板核对
        dl = P.download_export(self.server.port, self.server.token, ex_id)
        self.assertEqual(dl.status, 200)
        self.assertEqual(hashlib.sha256(dl.body).hexdigest(), det["manifest"]["file_sha256"])
        out_wb = P.read_workbook_cells(dl.body)
        self.assertEqual(out_wb["sheetnames"], ref_wb["sheetnames"])
        for sheet in ref_wb["sheetnames"]:
            self.assertEqual(out_wb["sheets"][sheet]["state"], ref_wb["sheets"][sheet]["state"], f"{sheet} 可见性")
            if sheet != "商品推广活动":
                # 隐藏表逐单元格与参考模板完全一致
                self.assertEqual(out_wb["sheets"][sheet]["rows"], ref_wb["sheets"][sheet]["rows"], f"{sheet} 隐藏表内容")
                self.assertEqual(out_wb["sheets"][sheet]["max_row"], ref_wb["sheets"][sheet]["max_row"], sheet)
                self.assertEqual(out_wb["sheets"][sheet]["max_col"], ref_wb["sheets"][sheet]["max_col"], sheet)
            else:
                self.assertEqual(out_wb["sheets"][sheet]["max_col"], 59)
                self.assertEqual(out_wb["sheets"][sheet]["rows"][0], ref_wb["sheets"][sheet]["rows"][0])
                self.assertEqual(out_wb["sheets"][sheet]["max_row"], 6)  # header + 5 rows
        main_rows = out_wb["sheets"]["商品推广活动"]["rows"][1:]
        # 逐行核对中文填写、暂停/调价区分、必要 ID、AW:BG 空、无无关字段
        r_cp, r_gp, r_kw_bid, r_kw_pause, r_tg = main_rows
        self.assertEqual((row_cols(r_cp, "实体层级"), row_cols(r_cp, "操作"), row_cols(r_cp, "广告活动编号"), row_cols(r_cp, "状态")), ("广告活动", "更新", "C1", "已暂停"))
        self.assertIsNone(row_cols(r_cp, "广告组编号"))
        self.assertIsNone(row_cols(r_cp, "竞价"))
        self.assertEqual((row_cols(r_gp, "实体层级"), row_cols(r_gp, "操作"), row_cols(r_gp, "广告活动编号"), row_cols(r_gp, "广告组编号"), row_cols(r_gp, "状态")), ("广告组", "更新", "C1", "G1", "已暂停"))
        self.assertIsNone(row_cols(r_gp, "竞价"))
        # 关键词 A1 调价：AB=0.95 数值、R 空、保留 D/E/H/AC/AF、前导零文本
        self.assertEqual((row_cols(r_kw_bid, "实体层级"), row_cols(r_kw_bid, "操作"), row_cols(r_kw_bid, "广告活动编号"), row_cols(r_kw_bid, "广告组编号")), ("关键词", "更新", "C1", "G1"))
        self.assertEqual(row_cols(r_kw_bid, "关键词编号"), "00101")
        self.assertIsInstance(row_cols(r_kw_bid, "关键词编号"), str)
        self.assertEqual(row_cols(r_kw_bid, "关键词文本"), "demo term")
        self.assertEqual(row_cols(r_kw_bid, "匹配类型"), "精准")
        self.assertEqual(row_cols(r_kw_bid, "竞价"), 0.95)
        self.assertIsInstance(row_cols(r_kw_bid, "竞价"), (int, float))
        self.assertIsNone(row_cols(r_kw_bid, "状态"))
        # 关键词 A2 暂停：R=已暂停，AB 空，D/E/H/AC/AF 保留
        self.assertEqual((row_cols(r_kw_pause, "实体层级"), row_cols(r_kw_pause, "操作"), row_cols(r_kw_pause, "广告活动编号"), row_cols(r_kw_pause, "广告组编号")), ("关键词", "更新", "C2", "G2"))
        self.assertEqual(row_cols(r_kw_pause, "关键词编号"), "00102")
        self.assertEqual(row_cols(r_kw_pause, "关键词文本"), "DEMO TERM")
        self.assertEqual(row_cols(r_kw_pause, "匹配类型"), "广泛")
        self.assertEqual(row_cols(r_kw_pause, "状态"), "已暂停")
        self.assertIsNone(row_cols(r_kw_pause, "竞价"))
        # 商品定向暂停：I=T0001、D/E 保留、R=已暂停、AB 空
        self.assertEqual((row_cols(r_tg, "实体层级"), row_cols(r_tg, "操作"), row_cols(r_tg, "广告活动编号"), row_cols(r_tg, "广告组编号"), row_cols(r_tg, "商品投放 ID"), row_cols(r_tg, "状态")), ("商品定向", "更新", "C1", "G1", "T0001", "已暂停"))
        self.assertIsNone(row_cols(r_tg, "竞价"))
        self.assertIsNone(row_cols(r_tg, "关键词编号"))
        # 所有行 AW:BG 留空；广告组默认竞价/每日预算/广告位等未写
        for idx, row in enumerate(main_rows):
            for h in P.METRIC_HEADERS:
                self.assertIsNone(row_cols(row, h), f"row{idx} {h}")
            self.assertIsNone(row_cols(row, "广告组默认竞价"))
            self.assertIsNone(row_cols(row, "每日预算"))
        # 未选中的 A1 若为暂停候选不会额外出现未选行；主表恰好 5 行
        self.assertEqual(len(main_rows), 5)
        # 源文件与模板/参考模板哈希均未改变
        self.assertEqual(source_path.read_bytes(), source_bytes_before)
        self.assertEqual(hashlib.sha256(tpl_path.read_bytes()).hexdigest(), ref_sha)
        self.assertEqual(hashlib.sha256(P.REFERENCE_TEMPLATE.read_bytes()).hexdigest(), ref_sha)
        # 重新下载不增动作/历史
        self.assertEqual(P.download_export(self.server.port, self.server.token, ex_id).body, dl.body)
        self.assertEqual(self.db_count("export_run"), 1)
        self.assertEqual(self.db_count("action"), 5)
        self.assertEqual(len(list(Path(self.config.exports_dir).glob("*.xlsx"))), 1)
        # 确保未在仓库/测试夹具中复制参考模板（仅隔离临时目录）
        self.assertFalse((REPO_ROOT / "sp_upload_template_sanitized.xlsx").exists())
        self.assertFalse((REPO_ROOT / "templates" / "sp_upload_template.xlsx").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
